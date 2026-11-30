"""游标测量面板：上方阶跃响应、下方稳态偏差，各自独立计算。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .common import hbox, make_label, vbox

CURSOR_A_COLOR = "#F5A524"
CURSOR_B_COLOR = "#7B61FF"

if TYPE_CHECKING:
    from ..plot_widget import PlotPage


def _fmt(value: float, unit: str = "") -> str:
    if value == 0:
        return f"0{unit}"
    magnitude = abs(value)
    if magnitude >= 1000 or magnitude < 0.001:
        return f"{value:.3e}{unit}"
    return f"{value:.3f}{unit}"


def _fmt_ms(value: float) -> str:
    return f"{float(value):.1f} ms"


def _cross_time(times: np.ndarray, norm: np.ndarray, level: float) -> float | None:
    index = np.nonzero(norm >= level)[0]
    if index.size == 0:
        return None
    i = int(index[0])
    if i == 0:
        return float(times[0])
    y0, y1 = float(norm[i - 1]), float(norm[i])
    if y1 <= y0:
        return float(times[i])
    ratio = (level - y0) / (y1 - y0)
    return float(times[i - 1] + ratio * (times[i] - times[i - 1]))


def _step_metrics(
    times: np.ndarray,
    values: np.ndarray,
    band_pct: float,
    initial: float,
    setpoint: float,
) -> dict:
    y0 = float(initial)
    target = float(setpoint)
    y_final = float(np.mean(values[-max(3, min(30, len(values) // 100)) :]))
    delta = target - y0
    direction = 1.0 if delta >= 0 else -1.0
    target_norm = direction * delta
    norm = direction * (values - y0)

    if abs(delta) > 1e-9:
        peak_index = int(np.argmax(norm))
        overshoot_abs = max(0.0, float(norm[peak_index] - target_norm))
        overshoot_pct = overshoot_abs / abs(delta) * 100.0
        t10 = _cross_time(times, norm, 0.1 * target_norm)
        t90 = _cross_time(times, norm, 0.9 * target_norm)
        rise_time = max(0.0, t90 - t10) if t10 is not None and t90 is not None else 0.0
    else:
        peak_index = int(np.argmax(np.abs(values - y0)))
        overshoot_abs = 0.0
        overshoot_pct = 0.0
        rise_time = 0.0

    band = abs(delta) * band_pct / 100.0
    outside = np.nonzero(np.abs(values - target) > band)[0]
    settle_time = (
        float(times[min(int(outside[-1]) + 1, len(times) - 1)] - times[0])
        if outside.size
        else 0.0
    )
    return {
        "initial": y0,
        "final": y_final,
        "setpoint": target,
        "overshoot_pct": overshoot_pct,
        "overshoot_abs": overshoot_abs,
        "peak_time": float(times[peak_index] - times[0]),
        "rise_time": rise_time,
        "settle_time": settle_time,
    }


def _steady_metrics(values: np.ndarray, setpoint: float) -> dict:
    count = max(3, min(500, len(values) // 3))
    seg = np.asarray(values[-count:], dtype=float)
    dev = seg - float(setpoint)
    mean = float(np.mean(seg))
    return {
        "count": count,
        "mean": mean,
        "dev": mean - float(setpoint),
        "upper": max(0.0, float(np.max(dev))),
        "lower": min(0.0, float(np.min(dev))),
        "std": float(np.std(seg)),
        "rms": float(np.sqrt(np.mean(dev**2))),
    }


class _MetricCard(QFrame):
    def __init__(self, title: str, dark: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("metricCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 6, 12, 8)
        lay.setSpacing(3)
        self.setFixedHeight(68)
        self.title = QLabel(title)
        self.title.setObjectName("metricTitle")
        self.value = QLabel("--")
        self.value.setObjectName("metricValue")
        self.value.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        lay.addWidget(self.title)
        lay.addWidget(self.value)
        bg = "#2A3A4D" if dark else "#FFFFFF"
        border = "#3A4D63" if dark else "#E2E8F0"
        text_color = "#E2E8F0" if dark else "#334155"
        title_color = "#94A3B8" if dark else "#64748B"
        self.setStyleSheet(
            "#metricCard {"
            f" border: 1px solid {border};"
            " border-radius: 10px;"
            f" background: {bg};"
            "}"
            f"#metricTitle {{ color:{title_color}; font-size:12px; }}"
            f"#metricValue {{ color:{text_color}; font-size:22px; font-weight:700;"
            " font-family:Consolas; }"
        )

    def set_title(self, text: str) -> None:
        self.title.setText(text)

    def set_value(self, text: str) -> None:
        self.value.setText(text)


class _ValueField(QFrame):
    """数值输入：可自动取 A 段、手动填写，或绑定一路回传变量。"""

    edited = Signal()
    modeChanged = Signal()

    def __init__(
        self,
        title: str,
        color: str,
        dark: bool,
        base_options: list[str],
        parent=None,
    ):
        super().__init__(parent)
        self._base_options = list(base_options)
        self._updating = False
        self._user_edited = False
        self.ready = self._base_options[0] != "手动填写"

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(8)
        label = QLabel(title)
        label.setStyleSheet(f"color:{color};font-size:13px;font-weight:800;")
        label.setFixedWidth(74)
        self.spin = QDoubleSpinBox()
        self.spin.setRange(-1e6, 1e6)
        self.spin.setDecimals(4)
        self.spin.setFixedSize(104, 32)
        self.spin.setStyleSheet("font-size:13px;")
        self.spin.lineEdit().setPlaceholderText("填写")
        self.spin.valueChanged.connect(self._on_value_changed)
        self.combo = QComboBox()
        self.combo.setFixedSize(126, 32)
        self.combo.setStyleSheet("font-size:13px;")
        self.combo.addItems(self._base_options)
        self.combo.currentIndexChanged.connect(self._on_mode_changed)
        lay.addWidget(label)
        lay.addWidget(self.spin)
        lay.addWidget(self.combo)
        border = "#3A4D63" if dark else "#E2E8F0"
        bg = "#2A3A4D" if dark else "#FFFFFF"
        self.setStyleSheet(
            f"QFrame {{ border:1px solid {border}; border-radius:8px; background:{bg}; }}"
        )
        self._apply_mode()

    def mode(self) -> str:
        return self.combo.currentText()

    def is_manual(self) -> bool:
        return self.mode() == "手动填写"

    def value(self) -> float:
        return float(self.spin.value())

    def set_value(self, value: float) -> None:
        self._updating = True
        try:
            self.spin.setValue(float(value))
        finally:
            self._updating = False
        self._apply_mode()

    def set_variables(self, names: list[str]) -> None:
        previous = self.combo.currentText()
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItems(self._base_options + list(names))
        index = self.combo.findText(previous)
        self.combo.setCurrentIndex(max(0, index))
        self.combo.blockSignals(False)
        self._apply_mode()

    def _apply_mode(self) -> None:
        manual = self.is_manual()
        self.spin.setReadOnly(not manual)
        self.ready = (
            not manual
            or self._user_edited
            or (manual and abs(self.spin.value()) > 1e-12)
        )
        self.modeChanged.emit()

    def _on_value_changed(self, _value: float) -> None:
        if self._updating:
            return
        if self.is_manual():
            self._user_edited = True
        self.ready = True
        self.edited.emit()

    def _on_mode_changed(self) -> None:
        self._apply_mode()


class MeasureDialog(QDialog):
    """上下两段式测量面板：阶跃响应 / 稳态偏差，分别计算。"""

    def __init__(self, page: "PlotPage", dark: bool = False, parent=None):
        super().__init__(parent)
        self.dark = dark
        self.page: PlotPage | None = None
        self.data: dict | None = None
        self.names: list[str] = []
        self._ready = False
        self._signal_bound = False

        self.setWindowTitle("游标测量 · 自动控制性能")
        self.setMinimumSize(980, 760)
        self.resize(1060, 940)
        self.setModal(False)
        self._build()
        self._ready = True
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._sync_fields)
        self._timer.start()
        self.set_page(page)
        self._sync_fields()
        self.calculate_step()
        self.calculate_steady()

    # ---------- 界面 ----------
    def _build(self) -> None:
        root = vbox((14, 12, 14, 12), 8)
        header = QFrame()
        header.setObjectName("measureHeader")
        header.setStyleSheet(
            "#measureHeader { border:1px solid "
            + ("#3A4D63" if self.dark else "#E2E8F0")
            + "; border-radius:10px; background:"
            + ("#26364A" if self.dark else "#F1F5F9")
            + "; }"
        )
        hlay = QHBoxLayout(header)
        hlay.setContentsMargins(14, 8, 14, 8)
        title = QLabel("游标测量")
        title.setStyleSheet(
            f"color:{'#E2E8F0' if self.dark else '#334155'};font-size:21px;font-weight:800;"
        )
        sub_color = "#94A3B8" if self.dark else "#64748B"
        self.range_label = QLabel("游标范围：--")
        self.range_label.setStyleSheet(f"color:{sub_color};font-size:13px;")
        self.range_label.setTextFormat(Qt.TextFormat.RichText)
        top = hbox(spacing=10)
        top.addWidget(title)
        top.addStretch(1)
        top.addWidget(self.range_label)
        sub = QLabel(
            "设 A / B 后两块各自点「计算」；初始值可自动取 A 段，设定值可绑回传变量或手填"
        )
        sub.setStyleSheet(f"color:{sub_color};font-size:13px;")
        text = QVBoxLayout()
        text.addLayout(top)
        text.addWidget(sub)
        hlay.addLayout(text)
        root.addWidget(header)

        self.step_table = self._make_table(
            [
                "通道", "初始值 A", "设定值", "超调%", "超调值",
                "峰值时间", "上升时间", "调节时间",
            ]
        )
        self.steady_table = self._make_table(
            ["通道", "均值", "偏差", "上偏差", "下偏差", "标准差", "RMS 偏差"]
        )
        self._build_step_section(root)
        self._build_steady_section(root)
        self.setLayout(root)

    def _section_frame(self) -> tuple[QFrame, QHBoxLayout]:
        frame = QFrame()
        frame.setObjectName("measureSection")
        border = "#3A4D63" if self.dark else "#E2E8F0"
        bg = "#252526" if self.dark else "#FFFFFF"
        frame.setStyleSheet(
            f"QFrame#measureSection {{ border:1px solid {border};"
            f" border-radius:10px; background:{bg}; }}"
        )
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(10, 6, 10, 8)
        lay.setSpacing(6)
        return frame, lay

    def _section_header(self, title: str, color: str) -> tuple[QHBoxLayout, QPushButton]:
        row = hbox(spacing=8)
        label = QLabel(title)
        label.setStyleSheet(f"color:{color};font-size:15px;font-weight:800;")
        row.addWidget(label)
        row.addStretch(1)
        btn = QPushButton("计算")
        btn.setObjectName("measureCalc")
        btn.setFixedSize(70, 32)
        btn.setStyleSheet(
            "QPushButton#measureCalc {"
            " background:#2d7ef1; color:white; border:none; border-radius:8px;"
            " font-size:15px; font-weight:800; }"
            "QPushButton#measureCalc:hover { background:#1f6fe0; }"
            "QPushButton#measureCalc:pressed { background:#175bb5; }"
        )
        btn.clicked.connect(lambda _=False: self._on_calculate(title))
        row.addWidget(btn)
        return row, btn

    def _build_step_section(self, parent: QVBoxLayout) -> None:
        frame, lay = self._section_frame()
        head, _ = self._section_header("阶跃响应", CURSOR_A_COLOR)
        lay.addLayout(head)

        controls = hbox(spacing=8)
        ch_label = make_label("通道", "tinyMuted")
        ch_label.setStyleSheet(
            f"color:{'#94A3B8' if self.dark else '#64748B'};"
            "font-size:13px;font-weight:700;"
        )
        controls.addWidget(ch_label)
        self.step_channel_combo = QComboBox()
        self.step_channel_combo.setFixedSize(160, 32)
        self.step_channel_combo.setStyleSheet("font-size:13px;")
        self.step_channel_combo.currentIndexChanged.connect(self.calculate_step)
        controls.addWidget(self.step_channel_combo)
        band_label = make_label("调节带", "tinyMuted")
        band_label.setStyleSheet(
            f"color:{'#94A3B8' if self.dark else '#64748B'};"
            "font-size:13px;font-weight:700;"
        )
        controls.addWidget(band_label)
        self.band_combo = QComboBox()
        self.band_combo.addItems(["±2%", "±5%"])
        self.band_combo.setFixedSize(90, 32)
        self.band_combo.setStyleSheet("font-size:13px;")
        self.band_combo.setToolTip("用于阶跃页计算调节时间")
        self.band_combo.currentIndexChanged.connect(self.calculate_step)
        controls.addWidget(self.band_combo)
        controls.addStretch(1)
        lay.addLayout(controls)

        fields = hbox(spacing=8)
        self.initial_field = _ValueField(
            "初始值 A", CURSOR_A_COLOR, self.dark, ["自动 A 段", "手动填写"]
        )
        self.step_setpoint_field = _ValueField(
            "设定值", CURSOR_B_COLOR, self.dark, ["手动填写"]
        )
        fields.addWidget(self.initial_field)
        fields.addWidget(self.step_setpoint_field)
        fields.addStretch(1)
        lay.addLayout(fields)

        cards = hbox(spacing=10)
        self.step_cards = [
            _MetricCard("超调量", self.dark),
            _MetricCard("调节时间", self.dark),
            _MetricCard("峰值时间", self.dark),
        ]
        for card in self.step_cards:
            card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            cards.addWidget(card, 1)
        lay.addLayout(cards)
        self.step_table.setFixedHeight(220)
        lay.addWidget(self.step_table)
        parent.addWidget(frame)

    def _build_steady_section(self, parent: QVBoxLayout) -> None:
        frame, lay = self._section_frame()
        head, _ = self._section_header("稳态偏差", CURSOR_B_COLOR)
        lay.addLayout(head)

        controls = hbox(spacing=8)
        ch_label = make_label("通道", "tinyMuted")
        ch_label.setStyleSheet(
            f"color:{'#94A3B8' if self.dark else '#64748B'};"
            "font-size:13px;font-weight:700;"
        )
        controls.addWidget(ch_label)
        self.steady_channel_combo = QComboBox()
        self.steady_channel_combo.setFixedSize(160, 32)
        self.steady_channel_combo.setStyleSheet("font-size:13px;")
        self.steady_channel_combo.currentIndexChanged.connect(self.calculate_steady)
        controls.addWidget(self.steady_channel_combo)
        controls.addStretch(1)
        lay.addLayout(controls)

        fields = hbox(spacing=8)
        self.steady_setpoint_field = _ValueField(
            "设定值", CURSOR_B_COLOR, self.dark, ["手动填写"]
        )
        fields.addWidget(self.steady_setpoint_field)
        fields.addStretch(1)
        lay.addLayout(fields)

        cards = hbox(spacing=10)
        self.steady_cards = [
            _MetricCard("稳态均值", self.dark),
            _MetricCard("平均偏差", self.dark),
            _MetricCard("上 / 下偏差", self.dark),
        ]
        for card in self.steady_cards:
            card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            cards.addWidget(card, 1)
        lay.addLayout(cards)
        self.steady_table.setFixedHeight(220)
        lay.addWidget(self.steady_table)
        parent.addWidget(frame)

    def _make_table(self, headers: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header_bg = "#2A3A4D" if self.dark else "#F1F5F9"
        header_fg = "#E2E8F0" if self.dark else "#334155"
        border = "#3A4D63" if self.dark else "#E2E8F0"
        table.setStyleSheet(
            f"QTableWidget {{ border:1px solid {border}; border-radius:10px;"
            " gridline-color:rgba(120,150,190,30); font-size:13px; }"
            f"QHeaderView::section {{ background:{header_bg}; color:{header_fg};"
            " padding:8px; border:none; font-size:12px; font-weight:800; }"
        )
        return table

    # ---------- 数据 / 输入 ----------
    def set_page(self, page: "PlotPage") -> None:
        self._unbind_page()
        self.page = page
        self._bind_data()

    def _bind_data(self) -> None:
        if self.page is None:
            return
        if self._signal_bound:
            try:
                self.page.diffMeasured.disconnect(self._on_diff_measured)
            except (RuntimeError, TypeError):
                pass
            self._signal_bound = False
        self.data = self.page.measurement_data()
        self.names = [
            self.page.channel_names[i] for i in range(self.page.channel_count)
        ]
        for combo in (self.step_channel_combo, self.steady_channel_combo):
            previous = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("全部变量")
            combo.addItems(self.names)
            index = combo.findText(previous)
            combo.setCurrentIndex(max(0, index))
            combo.blockSignals(False)
        if self.data:
            start, end = float(self.data["a"]), float(self.data["b"])
            self.range_label.setText(
                f'<span style="color:{CURSOR_A_COLOR};">● 开始 A {start:.1f} ms</span>'
                f'　→　<span style="color:{CURSOR_B_COLOR};">● 结束 B {end:.1f} ms</span>'
                f'　·　跨度 {end - start:.1f} ms'
            )
        else:
            self.range_label.setText(
                f'<span style="color:{"#94A3B8" if self.dark else "#64748B"};">'
                "暂停后点击波形设 A / B 游标</span>"

            )
        try:
            self.page.diffMeasured.connect(self._on_diff_measured)
            self._signal_bound = True
        except (RuntimeError, TypeError):
            pass

    def _unbind_page(self) -> None:
        if self._signal_bound:
            try:
                self.page.diffMeasured.disconnect(self._on_diff_measured)
            except (RuntimeError, TypeError):
                pass
            self._signal_bound = False
        self.page = None

    def _on_diff_measured(self, _info: dict) -> None:
        if not self._ready or not self.isVisible():
            return
        self._bind_data()
        self._sync_fields()

    def _selected_names(self, combo: QComboBox) -> list[str]:
        text = combo.currentText()
        if text == "全部变量" or text not in self.names:
            return list(self.names)
        return [text]

    def _active_channel(self, combo: QComboBox) -> str:
        text = combo.currentText()
        if text == "全部变量" or text not in self.names:
            return self.names[0] if self.names else ""
        return text

    def _channel_values(self, name: str) -> np.ndarray | None:
        if self.data and name in self.data["values"]:
            return np.asarray(self.data["values"][name], dtype=float)
        if self.page and name in self.names:
            index = self.names.index(name)
            if index < len(self.page.buffers) and self.page.buffers[index]:
                return np.asarray(self.page.buffers[index], dtype=float)
        return None

    def _segment_mean(self, name: str, tail: bool) -> float | None:
        values = self._channel_values(name)
        if values is None or not values.size:
            return None
        n = max(3, min(30, values.size // 100))
        return float(np.mean(values[-n:] if tail else values[:n]))

    def _sync_fields(self) -> None:
        if not self._ready:
            return
        for field in (
            self.initial_field,
            self.step_setpoint_field,
            self.steady_setpoint_field,
        ):
            field.set_variables(self.names)
        pairs = (
            (self.initial_field, self._active_channel(self.step_channel_combo), False),
            (self.step_setpoint_field, "", True),
            (self.steady_setpoint_field, "", True),
        )
        for field, channel, tail in pairs:
            mode = field.mode()
            if mode == "手动填写":
                continue
            name = channel if mode == "自动 A 段" else mode
            value = self._segment_mean(name, tail)
            if value is not None:
                field.set_value(value)

    def _field_value(self, field: _ValueField, channel: str) -> float | None:
        mode = field.mode()
        if mode == "手动填写":
            return field.value() if field.ready else None
        name = channel if mode == "自动 A 段" else mode
        return self._segment_mean(name, mode != "自动 A 段")

    def _fit_table(self, table: QTableWidget) -> None:
        """按结果行数调整表格高度，至少 220px，最多 340px。"""
        table.setFixedHeight(min(340, max(220, 48 + table.rowCount() * 36)))

    def _placeholder(self, table: QTableWidget, cards: list[_MetricCard], text: str) -> None:
        table.setRowCount(1)
        table.setItem(0, 0, QTableWidgetItem(text))
        for card in cards:
            card.set_title("--")
            card.set_value("--")

    def closeEvent(self, event) -> None:
        self._timer.stop()
        self._unbind_page()
        super().closeEvent(event)

    # ---------- 计算 ----------
    def _on_calculate(self, title: str) -> None:
        if title == "阶跃响应":
            self.calculate_step()
        else:
            self.calculate_steady()

    def calculate_step(self) -> None:
        self.step_table.setRowCount(0)
        if not self.data:
            self._placeholder(self.step_table, self.step_cards, "暂停后拖动 A / B 游标即可测量")
            return
        channel = self._active_channel(self.step_channel_combo)
        selected = self._selected_names(self.step_channel_combo)
        initial = self._field_value(self.initial_field, channel)
        setpoint = self._field_value(self.step_setpoint_field, channel)
        if initial is None or setpoint is None:
            self._placeholder(
                self.step_table, self.step_cards, "请先填写或绑定初始值 A 与设定值"
            )
            return

        band = 5.0 if self.band_combo.currentIndex() == 1 else 2.0
        times = self.data["times"]
        rows = [
            _step_metrics(
                times,
                np.asarray(self.data["values"][name], dtype=float),
                band,
                initial,
                setpoint,
            )
            for name in selected
        ]
        for row, (name, metric) in enumerate(zip(selected, rows)):
            self._append_row(
                self.step_table,
                row,
                [
                    name,
                    _fmt(metric["initial"]),
                    _fmt(metric["setpoint"]),
                    f"{metric['overshoot_pct']:.2f}%",
                    _fmt(metric["overshoot_abs"]),
                    _fmt_ms(metric["peak_time"]),
                    _fmt_ms(metric["rise_time"]),
                    _fmt_ms(metric["settle_time"]),
                ],
            )
        self._fit_table(self.step_table)
        metric = rows[0]
        self.step_cards[0].set_title("超调量 % / 绝对值")
        self.step_cards[0].set_value(
            f"{metric['overshoot_pct']:.1f}%  /  {_fmt(metric['overshoot_abs'])}"
        )
        self.step_cards[1].set_title("调节时间")
        self.step_cards[1].set_value(_fmt_ms(metric["settle_time"]))
        self.step_cards[2].set_title("峰值时间")
        self.step_cards[2].set_value(_fmt_ms(metric["peak_time"]))

    def calculate_steady(self) -> None:
        self.steady_table.setRowCount(0)
        if not self.data:
            self._placeholder(
                self.steady_table, self.steady_cards, "暂停后拖动 A / B 游标即可测量"
            )
            return
        channel = self._active_channel(self.steady_channel_combo)
        selected = self._selected_names(self.steady_channel_combo)
        setpoint = self._field_value(self.steady_setpoint_field, channel)
        if setpoint is None:
            self._placeholder(self.steady_table, self.steady_cards, "请先填写或绑定设定值")
            return

        rows = [
            _steady_metrics(np.asarray(self.data["values"][name], dtype=float), setpoint)
            for name in selected
        ]
        for row, (name, metric) in enumerate(zip(selected, rows)):
            self._append_row(
                self.steady_table,
                row,
                [
                    name,
                    _fmt(metric["mean"]),
                    _fmt(metric["dev"]),
                    _fmt(metric["upper"]),
                    _fmt(metric["lower"]),
                    _fmt(metric["std"]),
                    _fmt(metric["rms"]),
                ],
            )
        self._fit_table(self.steady_table)
        metric = rows[0]
        self.steady_cards[0].set_title("稳态均值")
        self.steady_cards[0].set_value(_fmt(metric["mean"]))
        self.steady_cards[1].set_title("平均偏差")
        self.steady_cards[1].set_value(_fmt(metric["dev"]))
        self.steady_cards[2].set_title("上 / 下偏差")
        self.steady_cards[2].set_value(
            f"{_fmt(metric['upper'])} / {_fmt(metric['lower'])}"
        )

    @staticmethod
    def _append_row(table: QTableWidget, row: int, values: list[str]) -> None:
        table.insertRow(row)
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row, column, item)
        table.setRowHeight(row, 36)
