"""控件栏：三轴姿态、阈值状态灯、PID 调参卡片及其悬浮窗口。"""

from __future__ import annotations

import math
import time
from datetime import datetime

from PySide6.QtCore import QPoint, QPointF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QToolButton,
    QWidget,
)

from ..icons import icon
from .common import ICON_NEUTRAL, hbox, make_label, vbox
from .pid_tune import PidTuningCard

AXIS_COLORS = ("#E05252", "#1F9D67", "#2D7EF1")


class TriAxisWidget(QWidget):
    """轻量三轴姿态视图：根据三个角度旋转 XYZ 轴，不依赖 OpenGL。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.angles = [0.0, 0.0, 0.0]
        self._dark = False
        self.setMinimumHeight(170)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_dark(self, dark: bool) -> None:
        self._dark = bool(dark)
        self.update()

    def set_angles(self, angles: list[float]) -> None:
        self.angles = list(angles) + [0.0] * (3 - len(angles))
        self.update()

    @staticmethod
    def _rotate_x(vec, angle: float):
        x, y, z = vec
        c, s = math.cos(angle), math.sin(angle)
        return x, y * c - z * s, y * s + z * c

    @staticmethod
    def _rotate_y(vec, angle: float):
        x, y, z = vec
        c, s = math.cos(angle), math.sin(angle)
        return x * c + z * s, y, -x * s + z * c

    @staticmethod
    def _rotate_z(vec, angle: float):
        x, y, z = vec
        c, s = math.cos(angle), math.sin(angle)
        return x * c - y * s, x * s + y * c, z

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, height = self.width(), self.height()
        cx, cy = width / 2.0, height / 2.0 + 4.0
        scale = max(42.0, min(width, height) * 0.31)

        grid = QColor("#DCE4EF" if not self._dark else "#3C3C3C")
        painter.setPen(QPen(grid, 1.0, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy + scale * 0.16), scale * 1.06, scale * 0.46)

        angles = self.angles[:3]
        basis = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        projected = []
        for index, vec in enumerate(basis):
            rotated = self._rotate_x(vec, angles[0])
            rotated = self._rotate_y(rotated, angles[1])
            rotated = self._rotate_z(rotated, angles[2])
            rotated = self._rotate_x(rotated, -0.34)
            rotated = self._rotate_y(rotated, 0.62)
            projected.append((rotated[2], index, rotated))

        label_font = QFont("Consolas")
        label_font.setPointSize(10)
        label_font.setBold(True)
        painter.setFont(label_font)
        for _, index, vec in sorted(projected):
            px = cx + vec[0] * scale
            py = cy - vec[1] * scale
            color = QColor(AXIS_COLORS[index])
            painter.setPen(QPen(color, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(cx, cy), QPointF(px, py))
            direction = math.atan2(py - cy, px - cx)
            for delta in (-0.42, 0.42):
                hx = px - math.cos(direction + delta) * 9.0
                hy = py - math.sin(direction + delta) * 9.0
                painter.drawLine(QPointF(px, py), QPointF(hx, hy))
            painter.setPen(color)
            painter.drawText(
                QPointF(
                    px + math.cos(direction) * 11.0,
                    py + math.sin(direction) * 11.0,
                ),
                "XYZ"[index],
            )

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#6B7A90" if not self._dark else "#B8C5D6"))
        painter.drawEllipse(QPointF(cx, cy), 3.2, 3.2)


class TriAxisCard(QFrame):
    """控件卡片：三轴视图 + X/Y/Z 独立通道绑定。"""

    closed = Signal(object)
    floatRequested = Signal(object)

    def __init__(self, unit: str = "deg", parent=None):
        super().__init__(parent)
        self.setObjectName("displayCard")
        self.unit = unit
        self.bindings: list[int | None] = [None, None, None]
        self._channel_key: tuple | None = None
        self._last_values = [0.0, 0.0, 0.0]
        self._has_value = [False, False, False]

        self.title_text = "三轴坐标系"
        lay = vbox((10, 8, 10, 10), 8)
        head = hbox(spacing=6)
        head.addWidget(make_label(self.title_text, "displayTitle"))
        head.addStretch(1)

        self.unit_deg = QPushButton("°")
        self.unit_deg.setObjectName("unitBtn")
        self.unit_deg.setProperty("unitSegment", "first")
        self.unit_deg.setCheckable(True)
        self.unit_deg.setChecked(self.unit == "deg")
        self.unit_deg.setFixedSize(30, 22)
        self.unit_deg.setToolTip("按角度制解释 Rx 数据")
        self.unit_deg.clicked.connect(lambda _=False: self.set_unit("deg"))
        head.addWidget(self.unit_deg)

        self.unit_rad = QPushButton("rad")
        self.unit_rad.setObjectName("unitBtn")
        self.unit_rad.setProperty("unitSegment", "last")
        self.unit_rad.setCheckable(True)
        self.unit_rad.setChecked(self.unit == "rad")
        self.unit_rad.setFixedSize(36, 22)
        self.unit_rad.setToolTip("按弧度制解释 Rx 数据")
        self.unit_rad.clicked.connect(lambda _=False: self.set_unit("rad"))
        head.addWidget(self.unit_rad)

        self.close_btn = QToolButton()
        self.close_btn.setObjectName("displayClose")
        self.close_btn.setIcon(icon("close", 12, ICON_NEUTRAL))
        self.close_btn.setToolTip("移除控件")
        self.close_btn.clicked.connect(lambda _=False: self.closed.emit(self))
        head.addWidget(self.close_btn)
        lay.addLayout(head)

        self.axis = TriAxisWidget()
        lay.addWidget(self.axis, 1)

        self.combos: list[QComboBox] = []
        self.value_labels: list[QLabel] = []
        for index, (letter, color) in enumerate(zip("XYZ", AXIS_COLORS)):
            row = hbox(spacing=6)
            letter_label = QLabel(letter)
            letter_label.setObjectName("axisLetter")
            letter_label.setStyleSheet(f"color: {color};")
            letter_label.setFixedWidth(14)
            combo = QComboBox()
            combo.setObjectName("axisBind")
            combo.addItem("不绑定", None)
            combo.currentIndexChanged.connect(
                lambda _=0, idx=index, box=combo: self._on_bind_changed(idx, box)
            )
            value_label = QLabel("--")
            value_label.setObjectName("axisValue")
            value_label.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            value_label.setMinimumWidth(62)
            row.addWidget(letter_label)
            row.addWidget(combo, 1)
            row.addWidget(value_label)
            lay.addLayout(row)
            self.combos.append(combo)
            self.value_labels.append(value_label)

        self.setLayout(lay)

    def _on_bind_changed(self, index: int, combo: QComboBox) -> None:
        self.bindings[index] = combo.currentData()
        self._refresh_text()

    def set_channels(self, count: int, names: list[str]) -> None:
        key = (count, tuple(names[:count]))
        if key == self._channel_key:
            return
        self._channel_key = key
        for index, combo in enumerate(self.combos):
            current = self.bindings[index]
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("不绑定", None)
            for channel in range(count):
                combo.addItem(f"{channel} · {names[channel]}", channel)
            position = combo.findData(current) if current is not None else 0
            combo.setCurrentIndex(max(0, position))
            combo.blockSignals(False)
            if current is not None and current >= count:
                self.bindings[index] = None

    def update_data(self, count: int, names: list[str], values: list[float]) -> None:
        self.set_channels(count, names)
        for index, binding in enumerate(self.bindings):
            if binding is not None and binding < count:
                raw = float(values[binding])
                self._last_values[index] = raw
                self._has_value[index] = True
            else:
                self._has_value[index] = False
        self._refresh_axis()
        self._refresh_text()

    def _refresh_axis(self) -> None:
        angles = [
            (
                math.radians(value)
                if self.unit == "deg"
                else value
            )
            if self._has_value[index]
            else 0.0
            for index, value in enumerate(self._last_values)
        ]
        self.axis.set_angles(angles)

    def _refresh_text(self) -> None:
        for index, label in enumerate(self.value_labels):
            if not self._has_value[index] or self.bindings[index] is None:
                label.setText("--")
                continue
            value = self._last_values[index]
            label.setText(
                f"{value:+.2f}°" if self.unit == "deg" else f"{value:+.4f} rad"
            )

    def set_unit(self, unit: str) -> None:
        self.unit = "rad" if unit == "rad" else "deg"
        self.unit_deg.setChecked(self.unit == "deg")
        self.unit_rad.setChecked(self.unit == "rad")
        self._refresh_axis()
        self._refresh_text()

    def set_dark(self, dark: bool) -> None:
        self.axis.set_dark(dark)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        child = self.childAt(event.position().toPoint())
        if isinstance(child, (QComboBox, QToolButton, QPushButton)):
            event.ignore()
            return
        self.floatRequested.emit(self)
        event.accept()


class ThresholdLampCard(QFrame):
    """阈值状态灯：按单条件或双限制显示正常/报警，并记录报警次数。"""

    closed = Signal(object)
    floatRequested = Signal(object)

    NORMAL = "正常"
    ALARM = "报警"
    STATUSES = (NORMAL, ALARM)
    OPERATORS = (">", ">=", "<", "<=", "==", "!=")
    MODE_SINGLE = "single"
    MODE_RANGE = "range"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.title_text = "阈值状态灯"
        self.setObjectName("displayCard")
        self.binding: int | None = None
        self._channel_key: tuple | None = None
        self._value = 0.0
        self._has_value = False
        self._mode = self.MODE_SINGLE
        self._operator = ">"
        self._target = 1.0
        self._low = -1.0
        self._high = 1.0
        self._seeded = False
        self._status = self.NORMAL
        self._dark = False
        self._events: list[str] = []
        self._alarm_count = 0
        self._active_start: float | None = None
        self._active_clock = ""
        self._active_condition = ""
        self._active_peak = 0.0

        lay = vbox((8, 6, 8, 8), 5)
        head = hbox(spacing=6)
        head.addWidget(make_label(self.title_text, "displayTitle"))
        head.addStretch(1)

        self.close_btn = QToolButton()
        self.close_btn.setObjectName("displayClose")
        self.close_btn.setIcon(icon("close", 12, ICON_NEUTRAL))
        self.close_btn.setToolTip("移除控件")
        self.close_btn.clicked.connect(lambda _=False: self.closed.emit(self))
        head.addWidget(self.close_btn)
        lay.addLayout(head)

        self.lamp_panel = QFrame()
        self.lamp_panel.setObjectName("lampPanel")
        self.lamp_panel.setToolTip("双击设置条件或范围并查看报警记录")
        lamp_lay = vbox((8, 6, 8, 6), 4)
        segment_row = hbox(spacing=4)
        self.segments: dict[str, QLabel] = {}
        for status in self.STATUSES:
            label = QLabel(status)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumHeight(24)
            label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self.segments[status] = label
            segment_row.addWidget(label, 1)
        lamp_lay.addLayout(segment_row)
        self.detail_label = QLabel("未绑定 · 双击设置")
        self.detail_label.setObjectName("tinyMuted")
        self.detail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lamp_lay.addWidget(self.detail_label)
        self.lamp_panel.setLayout(lamp_lay)
        lay.addWidget(self.lamp_panel)

        row = hbox(spacing=6)
        row.addWidget(make_label("通道"))
        self.combo = QComboBox()
        self.combo.setObjectName("axisBind")
        self.combo.currentIndexChanged.connect(self._on_bind_changed)
        row.addWidget(self.combo, 1)
        lay.addLayout(row)

        self.setLayout(lay)
        self._apply_status(self.NORMAL)

    def _seed_rule(self) -> None:
        pad = max(1.0, abs(self._value) * 0.1)
        if self._mode == self.MODE_RANGE:
            self._low = self._value - pad
            self._high = self._value + pad
        else:
            self._operator = ">"
            self._target = self._value + pad
        self._seeded = True

    def _on_bind_changed(self) -> None:
        self.binding = self.combo.currentData()
        self._seeded = False
        self.clear_log()
        self._refresh()

    def set_rule(self, operator: str, target: float) -> None:
        self._mode = self.MODE_SINGLE
        self._operator = operator if operator in self.OPERATORS else ">"
        self._target = float(target)
        self._seeded = True
        self._refresh()

    def set_range(self, low: float, high: float) -> None:
        if low >= high:
            high = low + max(1.0, abs(high) * 0.01)
        self._mode = self.MODE_RANGE
        self._low = low
        self._high = high
        self._seeded = True
        self._refresh()

    def switch_mode(self, mode: str) -> None:
        self._mode = self.MODE_RANGE if mode == self.MODE_RANGE else self.MODE_SINGLE
        self.clear_log()
        self._seeded = False
        self._status = self.NORMAL
        if self._has_value:
            self._seed_rule()
        self._refresh()

    def set_channels(self, count: int, names: list[str]) -> None:
        key = (count, tuple(names[:count]))
        if key == self._channel_key:
            return
        self._channel_key = key
        current = self.binding
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItem("不绑定", None)
        for channel in range(count):
            self.combo.addItem(f"{channel} · {names[channel]}", channel)
        position = self.combo.findData(current) if current is not None else 0
        self.combo.setCurrentIndex(max(0, position))
        self.combo.blockSignals(False)
        if current is not None and current >= count:
            self.binding = None

    def update_data(self, count: int, names: list[str], values: list[float]) -> None:
        self.set_channels(count, names)
        if self.binding is not None and self.binding < count:
            self._value = float(values[self.binding])
            self._has_value = True
            if not self._seeded:
                self._seed_rule()
        else:
            self._has_value = False
        self._refresh()

    def auto_rule(self) -> None:
        self.clear_log()
        self._seeded = False
        self._status = self.NORMAL
        if self._has_value:
            self._seed_rule()
        self._refresh()

    def _rule_text(self) -> str:
        if self._mode == self.MODE_RANGE:
            return f"{self._low:+.4f}~{self._high:+.4f}外"
        return f"{self._operator} {self._target:+.4f}"

    def _evaluate(self, value: float) -> bool:
        alarming = self._status == self.ALARM
        if self._mode == self.MODE_RANGE:
            hysteresis = max(
                1e-9, max(abs(self._low), abs(self._high)) * 0.02
            )
            lower = self._low - hysteresis if alarming else self._low
            upper = self._high + hysteresis if alarming else self._high
            return value < lower or value > upper
        target = self._target
        tolerance = max(1e-9, abs(target) * 1e-6)
        hysteresis = max(1e-9, abs(target) * 0.02)
        operator = self._operator
        if operator == ">":
            return value > (target - hysteresis if alarming else target)
        if operator == ">=":
            return value >= (target - hysteresis if alarming else target)
        if operator == "<":
            return value < (target + hysteresis if alarming else target)
        if operator == "<=":
            return value <= (target + hysteresis if alarming else target)
        if operator == "==":
            return abs(value - target) <= tolerance + (
                hysteresis if alarming else 0.0
            )
        if operator == "!=":
            return abs(value - target) > tolerance + (
                hysteresis if alarming else 0.0
            )
        return False

    def _classify(self) -> tuple[str, str]:
        status = self.ALARM if self._evaluate(self._value) else self.NORMAL
        return status, self._rule_text()

    def _start_alarm(self, condition: str) -> None:
        self._alarm_count += 1
        self._active_start = time.monotonic()
        self._active_clock = datetime.now().strftime("%H:%M:%S")
        self._active_condition = condition
        self._active_peak = self._value

    def _update_alarm(self) -> None:
        if self._mode == self.MODE_RANGE:
            if self._value < self._low:
                self._active_peak = min(self._active_peak, self._value)
            elif self._value > self._high:
                self._active_peak = max(self._active_peak, self._value)
            return
        if self._operator in (">", ">="):
            self._active_peak = max(self._active_peak, self._value)
        elif self._operator in ("<", "<="):
            self._active_peak = min(self._active_peak, self._value)
        elif abs(self._value - self._target) > abs(
            self._active_peak - self._target
        ):
            self._active_peak = self._value

    def _finish_alarm(self) -> None:
        if self._active_start is None:
            return
        duration = time.monotonic() - self._active_start
        self._events.append(
            f"{self._active_clock}  条件 {self._active_condition}  "
            f"数值 {self._active_peak:+.4f}  持续 {duration:.1f}s"
        )
        if len(self._events) > 200:
            self._events = self._events[-200:]
        self._active_start = None

    def clear_log(self) -> None:
        self._events.clear()
        self._alarm_count = 0
        self._active_start = None
        self._active_clock = ""
        self._active_condition = ""
        self._active_peak = 0.0

    def format_log(self) -> str:
        channel = (
            self.combo.currentText() if self.combo.currentIndex() > 0 else "未绑定"
        )
        header = (
            f"通道：{channel}    条件 {self._rule_text()}    "
            f"报警 {self._alarm_count} 次"
        )
        events = list(self._events)
        if self._active_start is not None:
            events.append(
                f"{self._active_clock}  条件 {self._active_condition}  "
                f"数值 {self._active_peak:+.4f}  持续中"
            )
        if not events:
            return header + "\n\n暂无报警记录。"
        return "\n".join([header, ""] + events)

    def _refresh(self) -> None:
        if not self._has_value or self.binding is None:
            self._finish_alarm()
            self._status = self.NORMAL
            self._apply_status("未绑定", "未绑定 · 双击设置")
            return
        previous = self._status
        status, detail = self._classify()
        self._status = status
        if status == self.ALARM:
            if previous != self.ALARM:
                self._start_alarm(detail)
            else:
                self._update_alarm()
        elif previous == self.ALARM:
            self._finish_alarm()
        parts = [f"{self._value:+.4f}", detail, f"报警 {self._alarm_count} 次"]
        self._apply_status(status, " · ".join(parts))

    def _set_detail(self, text: str) -> None:
        width = self.detail_label.width() or 160
        metrics = QFontMetrics(self.detail_label.font())
        self.detail_label.setText(
            metrics.elidedText(text, Qt.TextElideMode.ElideRight, width)
        )

    def _apply_status(self, status: str, detail: str = "") -> None:
        light = {
            self.NORMAL: ("#1F9D67", "#EAF7F1", "#A7D9C3"),
            self.ALARM: ("#E05252", "#FDECEC", "#F0AAAA"),
            "未绑定": ("#8A94A6", "#F1F3F6", "#D8DEE8"),
        }
        dark = {
            self.NORMAL: ("#2E9E68", "#243B32", "#3E6B55"),
            self.ALARM: ("#C94B4B", "#4A2C2C", "#7A4444"),
            "未绑定": ("#5D6675", "#33383F", "#4A505A"),
        }
        active, panel_bg, panel_border = (dark if self._dark else light).get(
            status, light["未绑定"]
        )
        idle_bg, idle_fg = (
            ("#3A4048", "#8A94A6") if self._dark else ("#E7EBF1", "#98A2B3")
        )
        for name, label in self.segments.items():
            if name == status:
                label.setStyleSheet(
                    f"QLabel {{ background: {active}; color: #FFFFFF; "
                    "border-radius: 6px; font-weight: 700; }"
                )
            else:
                label.setStyleSheet(
                    f"QLabel {{ background: {idle_bg}; color: {idle_fg}; "
                    "border-radius: 6px; }"
                )
        self.lamp_panel.setStyleSheet(
            f"QFrame#lampPanel {{ background: {panel_bg}; "
            f"border: 1px solid {panel_border}; border-radius: 8px; }}"
        )
        self._set_detail(detail or "未绑定 · 双击设置")

    def set_dark(self, dark: bool) -> None:
        self._dark = bool(dark)
        self._apply_status(self._status, self.detail_label.text())

    def _show_settings(self) -> None:
        ThresholdSettingsDialog(self, self.window()).exec()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        child = self.childAt(event.position().toPoint())
        if child is self.lamp_panel or (
            child is not None and self.lamp_panel.isAncestorOf(child)
        ):
            self._show_settings()
            event.accept()
            return
        if isinstance(child, (QComboBox, QDoubleSpinBox, QToolButton, QPushButton)):
            event.ignore()
            return
        self.floatRequested.emit(self)
        event.accept()


class ThresholdSettingsDialog(QDialog):
    """阈值状态灯的条件设置与报警记录。"""

    def __init__(self, card: ThresholdLampCard, parent=None):
        super().__init__(parent)
        self._card = card
        self.setWindowTitle(f"{card.title_text} · 设置与记录")
        self.setMinimumSize(420, 360)
        lay = vbox((14, 12, 14, 14), 8)

        top = hbox(spacing=6)
        self.mode_combo = QComboBox()
        self.mode_combo.setObjectName("modeCombo")
        self.mode_combo.addItem("单条件", card.MODE_SINGLE)
        self.mode_combo.addItem("双限制", card.MODE_RANGE)
        self._set_combo(self.mode_combo, card._mode)
        top.addWidget(self.mode_combo)
        self.summary = make_label("", "tinyMuted")
        self.summary.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        top.addWidget(self.summary, 1)
        lay.addLayout(top)

        self.pages = QStackedWidget()

        single_page = QWidget()
        single_row = hbox(spacing=6)
        self.op_combo = QComboBox()
        self.op_combo.setObjectName("conditionCombo")
        for label, symbol in (
            ("大于 >", ">"),
            ("大于等于 >=", ">="),
            ("小于 <", "<"),
            ("小于等于 <=", "<="),
            ("等于 ==", "=="),
            ("不等于 !=", "!="),
        ):
            self.op_combo.addItem(label, symbol)
        single_row.addWidget(self.op_combo, 1)
        self.value_spin = self._make_spin(card._target)
        single_row.addWidget(self.value_spin, 1)
        single_page.setLayout(single_row)
        self.pages.addWidget(single_page)

        range_page = QWidget()
        range_row = hbox(spacing=6)
        low_label = make_label("下限")
        low_label.setFixedWidth(30)
        range_row.addWidget(low_label)
        self.low_spin = self._make_spin(card._low)
        range_row.addWidget(self.low_spin, 1)
        high_label = make_label("上限")
        high_label.setFixedWidth(30)
        range_row.addWidget(high_label)
        self.high_spin = self._make_spin(card._high)
        range_row.addWidget(self.high_spin, 1)
        range_page.setLayout(range_row)
        self.pages.addWidget(range_page)
        lay.addWidget(self.pages)

        actions = hbox(spacing=8)
        auto_btn = QPushButton("按当前值生成")
        auto_btn.setToolTip("按当前值生成对应的条件或范围")
        auto_btn.clicked.connect(self._auto)
        clear_btn = QPushButton("清空记录")
        clear_btn.clicked.connect(self._clear)
        actions.addWidget(auto_btn)
        actions.addWidget(clear_btn)
        actions.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.close)
        actions.addWidget(close_btn)
        lay.addLayout(actions)

        self.text = QTextEdit()
        self.text.setReadOnly(True)
        lay.addWidget(self.text, 1)
        self.setLayout(lay)

        self._sync_controls()
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.op_combo.currentIndexChanged.connect(self._apply_single)
        self.value_spin.valueChanged.connect(self._apply_single)
        self.low_spin.valueChanged.connect(self._apply_range)
        self.high_spin.valueChanged.connect(self._apply_range)
        self._refresh_text()

    @staticmethod
    def _make_spin(value: float) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setObjectName("thresholdSpin")
        spin.setDecimals(4)
        spin.setRange(-1e9, 1e9)
        spin.setSingleStep(0.1)
        spin.setValue(value)
        return spin

    @staticmethod
    def _set_spin(spin: QDoubleSpinBox, value: float) -> None:
        spin.blockSignals(True)
        spin.setValue(value)
        spin.blockSignals(False)

    @staticmethod
    def _set_combo(combo: QComboBox, value: str) -> None:
        combo.blockSignals(True)
        combo.setCurrentIndex(max(0, combo.findData(value)))
        combo.blockSignals(False)

    def _sync_controls(self) -> None:
        card = self._card
        self._set_combo(self.mode_combo, card._mode)
        self._set_combo(self.op_combo, card._operator)
        self._set_spin(self.value_spin, card._target)
        self._set_spin(self.low_spin, card._low)
        self._set_spin(self.high_spin, card._high)
        self.pages.setCurrentIndex(0 if card._mode == card.MODE_SINGLE else 1)

    def _on_mode_changed(self) -> None:
        self._card.switch_mode(self.mode_combo.currentData())
        self._sync_controls()
        self._refresh_text()

    def _apply_single(self) -> None:
        self._card.set_rule(self.op_combo.currentData(), self.value_spin.value())
        self._refresh_text()

    def _apply_range(self) -> None:
        self._card.set_range(self.low_spin.value(), self.high_spin.value())
        self._refresh_text()

    def _auto(self) -> None:
        self._card.auto_rule()
        self._sync_controls()
        self._refresh_text()

    def _clear(self) -> None:
        self._card.clear_log()
        self._refresh_text()

    def _refresh_text(self) -> None:
        card = self._card
        mode_name = "单条件" if card._mode == card.MODE_SINGLE else "双限制"
        self.summary.setText(
            f"{mode_name} · {card._rule_text()} · 报警 {card._alarm_count} 次"
        )
        self.text.setPlainText(card.format_log())


DisplayCard = TriAxisCard | ThresholdLampCard | PidTuningCard


class FloatingCardWindow(QWidget):
    """控件卡片的临时悬浮宿主；Esc 或关闭时把卡片放回原位置。"""

    restoreRequested = Signal(object)

    def __init__(self, card: DisplayCard, parent=None):
        super().__init__(parent)
        self.card = card
        self.setObjectName("floatingCardWindow")
        self.setWindowTitle(
            f"{getattr(card, 'title_text', '控件')} · 悬浮显示"
        )
        self.setWindowFlags(Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumSize(520, 620)
        lay = vbox((16, 12, 16, 16), 10)
        lay.addWidget(make_label("双击卡片空白处可放大，按 Esc 返回", "tinyMuted"))
        lay.addWidget(card, 1)
        self.setLayout(lay)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.restoreRequested.emit(self)
        super().closeEvent(event)


class DisplayWidgetsPanel(QFrame):
    """左侧控件栏：可添加三轴坐标系、阈值状态灯和 PID 调参卡片。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("displayPanel")
        self.setMinimumWidth(200)
        self._dark = False
        self._provider = None
        self._series_provider = None
        self._trial_provider = None
        self._slider_specs_provider = None
        self._slider_writer = None
        self._pid_bind_channels: tuple[int, int] | None = None
        self.cards: list[DisplayCard] = []
        self._floats: dict[DisplayCard, FloatingCardWindow] = {}
        self._anchors: dict[DisplayCard, tuple[int, QWidget]] = {}

        lay = vbox((12, 12, 12, 12), 10)
        head = hbox(spacing=6)
        head.addWidget(make_label("控件", "titleBlue"))
        head.addStretch(1)

        self.add_btn = QToolButton()
        self.add_btn.setObjectName("displayAdd")
        self.add_btn.setIcon(icon("plus", 16, "#2D7EF1"))
        self.add_btn.setFixedSize(28, 28)
        self.add_btn.setToolTip("添加控件")
        self.add_btn.clicked.connect(self._show_add_menu)
        head.addWidget(self.add_btn)
        lay.addLayout(head)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("displayScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.list_widget = QWidget()
        self.list_widget.setObjectName("displayList")
        self.list_layout = vbox((0, 0, 0, 0), 8)
        self.empty_hint = make_label(
            "暂无控件\n点击右上角 + 添加三轴坐标系、状态灯或 PID 调参", "tinyMuted"
        )
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setContentsMargins(0, 28, 0, 0)
        self.list_layout.addWidget(self.empty_hint)
        self.list_layout.addStretch(1)
        self.list_widget.setLayout(self.list_layout)
        self.scroll.setWidget(self.list_widget)
        lay.addWidget(self.scroll, 1)
        self.setLayout(lay)

    def set_provider(self, provider) -> None:
        self._provider = provider

    def set_series_provider(self, provider) -> None:
        self._series_provider = provider

    def set_trial_series_provider(self, provider) -> None:
        """按需返回指定时间段的原始数据，供 PID 试验判定使用。"""
        self._trial_provider = provider

    def _load_trial_series(self, start_ms: float, end_ms: float) -> dict:
        if self._trial_provider is None:
            return {}
        return self._trial_provider(start_ms, end_ms)

    def set_slider_io(self, specs_provider, writer) -> None:
        """供 PID 自动寻优读取滑块量程并写入参数。"""
        self._slider_specs_provider = specs_provider
        self._slider_writer = writer

    def set_pid_bind_channels(
        self, measure_channel: int | None, return_setpoint_channel: int | None = None
    ) -> None:
        """模拟模式下新增 PID 卡片时自动绑定的通道；None 表示不自动绑定。"""
        if measure_channel is None:
            self._pid_bind_channels = None
            return
        self._pid_bind_channels = (
            int(measure_channel),
            int(return_setpoint_channel or 0),
        )

    def _prepare_pid_card_options(self, card: PidTuningCard) -> None:
        """切模式时可能还没有采样数据，先补齐下拉框选项，避免绑定被重置。"""
        if not card._channel_names and self._provider is not None:
            _count, names, _values = self._provider()
            card._channel_names = list(names)
        if not card._slider_options and self._slider_specs_provider is not None:
            card._slider_options = list((self._slider_specs_provider() or {}).keys())

    def bind_pid_cards(
        self, measure_channel: int, return_setpoint_channel: int
    ) -> None:
        """模拟模式把已有 PID 卡片的测量与设定回传通道绑定好。"""
        for card in self.cards:
            if not isinstance(card, PidTuningCard):
                continue
            self._prepare_pid_card_options(card)
            card.measure_channel = int(measure_channel)
            card.return_setpoint_channel = int(return_setpoint_channel)
            card._refresh_bind_options()
            card._refresh_labels()

    def _load_slider_specs(self) -> dict:
        if self._slider_specs_provider is None:
            return {}
        return dict(self._slider_specs_provider() or {})

    def _write_slider(self, title: str, value: float) -> bool:
        if self._slider_writer is None:
            return False
        return bool(self._slider_writer(title, value))

    def _show_add_menu(self) -> None:
        menu = QMenu(self)
        menu.addAction("三轴坐标系").triggered.connect(self.add_tri_axis)
        menu.addAction("阈值状态灯").triggered.connect(self.add_threshold_lamp)
        menu.addAction("PID 调参").triggered.connect(self.add_pid_tuning)
        menu.exec(self.add_btn.mapToGlobal(QPoint(0, self.add_btn.height())))

    def add_tri_axis(self) -> None:
        self._add_card(TriAxisCard())

    def add_threshold_lamp(self) -> None:
        self._add_card(ThresholdLampCard())

    def add_pid_tuning(self) -> None:
        card = PidTuningCard()
        self._add_card(card)
        if self._pid_bind_channels is not None:
            self.bind_pid_cards(*self._pid_bind_channels)

    def ensure_pid_tuning_card(
        self,
        measure_channel: int,
        return_setpoint_channel: int | None,
        sliders: dict[str, str],
    ) -> PidTuningCard:
        """复用已有的 PID 卡片，没有才新建；按模拟 PID 配置一次性绑定好。"""
        card = next(
            (item for item in self.cards if isinstance(item, PidTuningCard)), None
        )
        if card is None:
            card = PidTuningCard()
            card._auto_pid_mode_card = True
            self._add_card(card)
        # 刚切换模式时还没有采样数据，先用完整通道名/滑块名填下拉框，
        # 否则 _sync_bindings() 会把刚设置的绑定重置成「不绑定」。
        self._prepare_pid_card_options(card)
        card.measure_channel = int(measure_channel)
        card.return_setpoint_channel = return_setpoint_channel
        card.slider_setpoint = sliders.get("setpoint")
        card.slider_p = sliders.get("P")
        card.slider_i = sliders.get("I")
        card.slider_d = sliders.get("D")
        card._refresh_bind_options()
        card._refresh_labels()
        return card

    def remove_auto_pid_tuning_card(self) -> None:
        for card in list(self.cards):
            if isinstance(card, PidTuningCard) and getattr(
                card, "_auto_pid_mode_card", False
            ):
                self.remove_card(card)

    def _add_card(self, card: DisplayCard) -> None:
        card.closed.connect(self.remove_card)
        card.floatRequested.connect(self.float_card)
        card.set_dark(self._dark)
        if isinstance(card, PidTuningCard):
            card.set_series_loader(self._load_trial_series)
            card.set_slider_io(self._load_slider_specs, self._write_slider)
        self.cards.append(card)
        self.list_layout.insertWidget(self.list_layout.count() - 1, card)
        self.empty_hint.hide()
        self.refresh_from_data()
        self.scroll.ensureWidgetVisible(card)

    def float_card(self, card: DisplayCard) -> None:
        if card in self._floats or card not in self.cards:
            return
        index = self.list_layout.indexOf(card)
        if index < 0:
            return
        placeholder = QWidget(self.list_widget)
        placeholder.setFixedHeight(card.height())
        self.list_layout.removeWidget(card)
        self.list_layout.insertWidget(index, placeholder)
        window = FloatingCardWindow(card, self)
        window.restoreRequested.connect(self._restore_float)
        self._floats[card] = window
        self._anchors[card] = (index, placeholder)
        window.show()
        window.raise_()
        window.activateWindow()

    def _restore_float(self, window: FloatingCardWindow) -> None:
        card = window.card
        if card not in self._floats:
            return
        index, placeholder = self._anchors.pop(card)
        self._floats.pop(card, None)
        window.layout().removeWidget(card)
        placeholder.setParent(None)
        self.list_layout.insertWidget(index, card)
        card.show()
        self.scroll.ensureWidgetVisible(card)

    def remove_card(self, card: DisplayCard) -> None:
        if card in self._floats:
            window = self._floats[card]
            self._restore_float(window)
            window.close()
        if card in self.cards:
            self.cards.remove(card)
        card.deleteLater()
        if not self.cards:
            self.empty_hint.show()

    def close_all_float_windows(self) -> None:
        for window in list(self._floats.values()):
            window.close()

    def refresh_from_data(self) -> None:
        if not self.cards:
            return
        if self._provider is not None:
            count, names, values = self._provider()
            for card in self.cards:
                card.update_data(count, names, values)
        if self._series_provider is not None:
            series = self._series_provider()
            for card in self.cards:
                if hasattr(card, "update_series"):
                    card.update_series(series)

    def set_dark(self, dark: bool) -> None:
        self._dark = bool(dark)
        for card in self.cards:
            card.set_dark(dark)
