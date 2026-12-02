"""基于 pyqtgraph 的波形页：外观与交互参考 VOFA+ / 示波器。

设计要点：
- 纯白画布 + 极浅网格 + 细描边 + Consolas 刻度，摆脱 pyqtgraph 默认的灰黑配色。
- 右上角半透明图例，随通道名称 / 颜色 / 可见性实时刷新。
- 暂停后鼠标移入显示十字游标和数值读数面板（含相对时间），运行中保持画布干净。
- 默认自动跟随：X 跟随最新数据窗口（连续记录时只跟随最近一段）、Y 贴合可见数据；
  滚轮只缩放纵轴，Ctrl + 滚轮只缩放横轴并继续跟随，拖动平移才冻结视图，双击波形恢复跟随。
"""

from __future__ import annotations

import math
import time
from collections import deque
from itertools import islice

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QLabel

from .theme import CHANNEL_COLORS


def _font(family: str, size: int, bold: bool = False) -> QFont:
    font = QFont(family)
    if size > 0:
        font.setPointSize(size)
    font.setBold(bold)
    return font


MAX_CHANNELS = 8
DT_MS = 1.0
X_RANGE_TOL = 0.01  # X 范围变化小于当前跨度 1% 时才跳过，跟随更连续
DISPLAY_POINTS = 240  # 默认约 240ms 视窗，30~50Hz 信号也能看清周期
Y_SMOOTH = 0.45

FFT_WINDOWS = {
    "hann": "Hann（通用）",
    "hamming": "Hamming",
    "blackman": "Blackman",
    "flattop": "Flat Top（幅值优先）",
    "rectangular": "矩形窗（整周期）",
}
FFT_SCALES = {
    "percent": "相对基波 (%)",
    "amplitude": "幅值",
    "dbc": "相对基波 (dBc)",
}
DEFAULT_FFT_SETTINGS = {
    "window": "hann",
    "fft_size": 0,
    "remove_dc": True,
    "scale": "percent",
    "db_floor": -100.0,
    "fundamental_min_hz": 0.5,
}


def _fft_window(name: str, n: int) -> np.ndarray:
    k = np.arange(n, dtype=float)
    phase = 2.0 * np.pi * k / n
    if name == "rectangular":
        return np.ones(n)
    if name == "hamming":
        return 0.54 - 0.46 * np.cos(phase)
    if name == "blackman":
        return 0.42 - 0.5 * np.cos(phase) + 0.08 * np.cos(2.0 * phase)
    if name == "flattop":
        return (
            0.21557895
            - 0.41663158 * np.cos(phase)
            + 0.27726316 * np.cos(2.0 * phase)
            - 0.083578947 * np.cos(3.0 * phase)
            + 0.006947368 * np.cos(4.0 * phase)
        )
    return 0.5 - 0.5 * np.cos(phase)


def _analyze_spectrum(times_ms: np.ndarray, samples: np.ndarray, settings: dict) -> dict | None:
    """参考 McuStdio：去均值 + 周期窗 + 单边谱 + 相干增益校正。"""
    n = min(int(settings.get("fft_size") or 4096), len(samples))
    while n > 8 and n & (n - 1):
        n -= 1
    if n < 8 or len(times_ms) < n:
        return None

    t = np.asarray(times_ms[-n:], dtype=float)
    y = np.asarray(samples[-n:], dtype=float)
    duration = (float(t[-1]) - float(t[0])) / 1000.0
    if duration <= 0 or not math.isfinite(duration):
        return None
    sample_rate = (n - 1) / duration

    uniform_t = np.linspace(float(t[0]), float(t[-1]), n)
    y = np.interp(uniform_t, t, y)
    if settings.get("remove_dc", True):
        y = y - float(np.mean(y))

    window = _fft_window(str(settings.get("window", "hann")), n)
    coherent = abs(float(np.sum(window))) or 1.0
    spectrum = np.fft.rfft(y * window)
    amplitudes = 2.0 * np.abs(spectrum) / coherent
    amplitudes[0] *= 0.5
    if n % 2 == 0 and amplitudes.size > 1:
        amplitudes[-1] *= 0.5
    frequencies = np.fft.rfftfreq(n, d=1.0 / sample_rate)
    resolution = sample_rate / n

    min_hz = float(settings.get("fundamental_min_hz", 0.5))
    min_idx = max(1, int(min_hz / max(resolution, 1e-9)))
    min_idx = min(min_idx, amplitudes.size - 1)
    fundamental_idx = min_idx + int(np.argmax(amplitudes[min_idx:]))
    reference = max(float(amplitudes[fundamental_idx]), 1e-12)

    scale = str(settings.get("scale", "percent"))
    if scale == "amplitude":
        values = amplitudes
    elif scale == "dbc":
        floor = float(settings.get("db_floor", -100.0))
        values = np.maximum(
            20.0 * np.log10(np.maximum(amplitudes / reference, 1e-300)), floor
        )
    else:
        values = amplitudes / reference * 100.0

    return {
        "frequencies": frequencies,
        "values": values,
        "sample_rate": sample_rate,
        "resolution": resolution,
        "nyquist": sample_rate * 0.5,
        "fundamental_hz": float(frequencies[fundamental_idx]),
        "fft_size": n,
    }


PLOT_THEMES = {
    "light": {
        "bg": "#FFFFFF",
        "border": "#D5DEEA",
        "tick": "#8A99AC",
        "grid_alpha": 0.5,
        "legend_brush": (255, 255, 255, 232),
        "legend_text": "#5B6B80",
        "watermark": (160, 186, 220, 34),
        "hint": (150, 168, 190, 190),
        "cursor": (96, 140, 196, 120),
        "diff_a": (245, 165, 36, 230),
        "diff_b": (123, 97, 255, 230),
        "readout_bg": "rgba(255, 255, 255, 244)",
        "readout_border": "#E2E9F2",
        "readout_text": "#4A5B70",
    },
    "dark": {
        "bg": "#1E1E1E",
        "border": "#3C3C3C",
        "tick": "#9D9D9D",
        "grid_alpha": 0.5,
        "legend_brush": (37, 37, 38, 236),
        "legend_text": "#CCCCCC",
        "watermark": (255, 255, 255, 14),
        "hint": (140, 140, 140, 190),
        "cursor": (120, 170, 255, 120),
        "diff_a": (255, 183, 77, 230),
        "diff_b": (167, 139, 250, 230),
        "readout_bg": "rgba(37, 37, 38, 246)",
        "readout_border": "#3C3C3C",
        "readout_text": "#D4D4D4",
    },
}

pg.setConfigOptions(antialias=True)


class PlotPage(pg.PlotWidget):
    """单个波形标签页：曲线、图例、暂停读数、通道可见性。"""

    contextMenuRequested = Signal(object)
    autoScaleRequested = Signal(bool)
    activated = Signal(object)
    diffMeasured = Signal(object)
    visibilityChanged = Signal(int, bool)

    def __init__(self, parent=None, dark: bool = False):
        pal = PLOT_THEMES["dark" if dark else "light"]
        self._palette = pal
        self._dark = bool(dark)
        super().__init__(parent=parent, background=pal["bg"])
        self.setMouseTracking(True)
        self.setMinimumHeight(180)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        plot = self.getPlotItem()
        # 数据已在 refresh 中按视窗裁剪，禁用 pyqtgraph 的二次裁切以免重绘时丢点
        plot.setClipToView(False)
        plot.hideButtons()
        plot.setMenuEnabled(False)
        plot.setContentsMargins(12, 6, 14, 4)
        plot.getViewBox().setBorder(pg.mkPen(pal["border"]))
        plot.getViewBox().setMouseEnabled(x=True, y=True)
        plot.getViewBox().setDefaultPadding(0.01)

        for axis_name in ("left", "bottom"):
            axis = plot.getAxis(axis_name)
            axis.setPen(pg.mkPen(pal["border"]))
            axis.setTextPen(pg.mkPen(pal["tick"]))
            tick_font = QFont("Consolas")
            tick_font.setPointSize(9)
            axis.setTickFont(tick_font)
            axis.setStyle(tickLength=-4, tickTextOffset=8, autoExpandTextSpace=False)
        plot.showGrid(x=True, y=True, alpha=pal["grid_alpha"])
        plot.hideAxis("top")
        plot.hideAxis("right")
        plot.setLabel("bottom", "时间 / ms")
        if hasattr(plot.getAxis("bottom"), "label"):
            plot.getAxis("bottom").label.setDefaultTextColor(QColor(pal["tick"]))
        plot.setXRange(0, 1200, padding=0)
        plot.setYRange(-5, 5, padding=0)

        # ---- 水印（挂在 ViewBox 上，使用像素坐标居中） ----
        self.watermark = pg.TextItem("VOFA", anchor=(0.5, 0.5), color=pal["watermark"])
        self.watermark.setFont(_font("Segoe UI", 44, True))
        self.watermark.setZValue(-20)
        # 直接挂到 ViewBox 上：这样坐标是像素坐标，可以稳定居中且不随数据平移
        self.watermark.setParentItem(plot.getViewBox())

        self.hint = pg.TextItem("等待数据…", anchor=(0.5, 0.5), color=pal["hint"])
        self.hint.setFont(_font("Microsoft YaHei UI", 12))
        self.hint.setZValue(-19)
        self.hint.setParentItem(plot.getViewBox())

        # ---- 曲线 ----
        self.curves: list[pg.PlotDataItem] = []
        self._colors: list[str] = list(CHANNEL_COLORS)
        for i in range(MAX_CHANNELS):
            curve = pg.PlotDataItem(pen=pg.mkPen(self._colors[i], width=1.6))
            # 绘制前已按视窗裁剪并抽样，关掉 pyqtgraph 的二次 downsample 更省 CPU
            curve.setClipToView(False)
            curve.setDownsampling(auto=False)
            try:
                curve.setSkipFiniteCheck(True)
            except AttributeError:  # 旧版本 pyqtgraph
                pass
            plot.addItem(curve)
            curve.setClipToView(False)
            self.curves.append(curve)

        # ---- 图例 ----
        self.legend = pg.LegendItem(
            offset=(-12, 12),
            brush=pg.mkBrush(*pal["legend_brush"]),
            pen=pg.mkPen(pal["border"]),
            labelTextColor=pal["legend_text"],
            labelTextSize="8pt",
            horSpacing=10,
            verSpacing=1,
        )
        self.legend.setParentItem(plot.getViewBox())
        self.legend.anchor((1, 0), (1, 0), offset=(-12, 12))
        self.legend.setZValue(60)
        self.legend.setVisible(False)
        self.legend.setCursor(Qt.CursorShape.PointingHandCursor)
        self.legend.sigSampleClicked.connect(self._on_legend_sample_clicked)
        self._legend_key: tuple | None = None
        self._legend_curves: dict[object, int] = {}

        self.fft_summary = pg.TextItem("", anchor=(0, 0), color=pal["legend_text"])
        self.fft_summary.setFont(_font("Consolas", 9))
        self.fft_summary.setParentItem(plot.getViewBox())
        self.fft_summary.setZValue(55)
        self.fft_summary.hide()

        # ---- 十字游标 ----
        self._vline = pg.InfiniteLine(
            angle=90,
            movable=False,
            pen=pg.mkPen(pal["cursor"], width=1, style=Qt.PenStyle.DashLine),
        )
        self._hline = pg.InfiniteLine(
            angle=0,
            movable=False,
            pen=pg.mkPen(pal["cursor"], width=1, style=Qt.PenStyle.DashLine),
        )
        for line in (self._vline, self._hline):
            line.setZValue(40)
            line.setVisible(False)
            plot.addItem(line, ignoreBounds=True)

        # ---- 测量游标 A / B：暂停后显示，可直接拖动 ----
        self._syncing_diff_lines = False
        self._diff_a_line = pg.InfiniteLine(
            angle=90,
            movable=True,
            pen=pg.mkPen(pal["diff_a"], width=2.4),
            label="▼A",
            labelOpts={"position": 0.97, "anchors": (0.5, 1.0)},
        )
        self._diff_b_line = pg.InfiniteLine(
            angle=90,
            movable=True,
            pen=pg.mkPen(pal["diff_b"], width=2.4, style=Qt.PenStyle.DashLine),
            label="▼B",
            labelOpts={"position": 0.97, "anchors": (0.5, 1.0)},
        )
        for index, line in enumerate((self._diff_a_line, self._diff_b_line)):
            line.setZValue(41)
            line.setVisible(False)
            line.sigPositionChanged.connect(
                lambda _line, idx=index: self._on_diff_line_dragged(idx, _line)
            )
            plot.addItem(line, ignoreBounds=True)
        self.diff_mode = False
        self._diff_times: list[float | None] = [None, None]
        self._pending_cursor: int | None = None  # 按 A/B 后等待点击放置
        self._x_base_ms = 0.0

        self._readout = QLabel(self.viewport())
        self._readout.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self._readout.setTextFormat(Qt.TextFormat.RichText)
        self._readout.setStyleSheet(self._readout_qss(pal))
        self._readout.hide()

        # 暂停提示不画在画布内：由主窗口统一放在波形卡片外（统计栏），避免遮挡曲线

        # ---- 数据 ----
        self.channel_count = 0
        self.channel_names = [f"I{i}" for i in range(MAX_CHANNELS)]
        self.visible = [True] * MAX_CHANNELS
        self.buffers: list[deque[float]] = [
            deque() for _ in range(MAX_CHANNELS)
        ]
        self.times: deque[float] = deque()
        # 增量 numpy 镜像：deque 保留给按索引访问，绘图/导出走镜像，
        # 避免每帧把整段历史从 deque 转成 ndarray（连续记录时点数无限增长）。
        self._np_times = np.empty(0, dtype=float)
        self._np_buffers = [np.empty(0, dtype=float) for _ in range(MAX_CHANNELS)]
        self._np_size = 0
        self._np_cap = 0
        self.display_points = DISPLAY_POINTS
        self.dt_ms = DT_MS
        self.sample_index = 0
        self.has_data = False
        self.auto_scale = True
        # 滚轮缩放后仍保持 X 跟随最新数据；仅拖动/平移才解冻视图
        self.follow_latest = True
        self._follow_span_ms: float | None = None  # 缩窗后的时间宽度
        self._last_manual_span: float | None = None
        self.inspect_mode = False
        self._next_cursor = 0
        self.plot_mode = "time"
        self.fft_settings = dict(DEFAULT_FFT_SETTINGS)
        self._x: np.ndarray | None = None
        self._ys: list[np.ndarray | None] = [None] * MAX_CHANNELS
        self._filled = [False] * MAX_CHANNELS
        self._drawn = False
        self._y_range: tuple[float, float] | None = None
        self._x_range: tuple[float, float] | None = None
        self._last_mouse: QPointF | None = None
        self._last_mouse_time: float | None = None
        self._readout_html = ""
        self._readout_refresh_at = 0.0

        plot.getViewBox().sigRangeChangedManually.connect(self._on_manual_range)

    # ---------- 主题 ----------
    @staticmethod
    def _readout_qss(pal: dict) -> str:
        return (
            "QLabel {"
            f" background: {pal['readout_bg']};"
            f" border: 1px solid {pal['readout_border']};"
            " border-radius: 8px;"
            " padding: 6px 10px;"
            f" color: {pal['readout_text']};"
            " font-family: Consolas, 'Microsoft YaHei UI';"
            " font-size: 12px;"
            "}"
        )

    def is_dark(self) -> bool:
        return self._dark

    def set_dark(self, dark: bool) -> None:
        """切换深浅配色：画布、坐标轴、网格、图例、游标与读数面板一起变。"""
        dark = bool(dark)
        if dark == self._dark:
            return
        self._dark = dark
        pal = PLOT_THEMES["dark" if dark else "light"]
        self._palette = pal
        self.setBackground(pal["bg"])

        plot = self.getPlotItem()
        plot.getViewBox().setBorder(pg.mkPen(pal["border"]))
        for axis_name in ("left", "bottom"):
            axis = plot.getAxis(axis_name)
            axis.setPen(pg.mkPen(pal["border"]))
            axis.setTextPen(pg.mkPen(pal["tick"]))
            if hasattr(axis, "label"):
                axis.label.setDefaultTextColor(QColor(pal["tick"]))
        plot.showGrid(x=True, y=True, alpha=pal["grid_alpha"])

        self.legend.setBrush(pg.mkBrush(*pal["legend_brush"]))
        self.legend.setPen(pg.mkPen(pal["border"]))
        self.legend.setLabelTextColor(pal["legend_text"])
        self.watermark.setColor(pal["watermark"])
        self.hint.setColor(pal["hint"])
        self.fft_summary.setColor(QColor(pal["legend_text"]))
        cursor_pen = pg.mkPen(pal["cursor"], width=1, style=Qt.PenStyle.DashLine)
        self._vline.setPen(cursor_pen)
        self._hline.setPen(cursor_pen)
        self._diff_a_line.setPen(pg.mkPen(pal["diff_a"], width=1.5))
        self._diff_b_line.setPen(
            pg.mkPen(pal["diff_b"], width=1.5, style=Qt.PenStyle.DashLine)
        )
        self._readout.setStyleSheet(self._readout_qss(pal))
        self.update()

    # ---------- 数据 ----------
    def _reserve_np(self, need: int) -> None:
        """按 2 倍扩容 numpy 镜像，摊还后每次追加只写一个元素。"""
        if need <= self._np_cap:
            return
        cap = max(1024, self._np_cap * 2)
        while cap < need:
            cap *= 2
        size = self._np_size
        times = np.empty(cap, dtype=float)
        times[:size] = self._np_times[:size]
        self._np_times = times
        for index in range(MAX_CHANNELS):
            array = np.empty(cap, dtype=float)
            array[:size] = self._np_buffers[index][:size]
            self._np_buffers[index] = array
        self._np_cap = cap

    def _np_t(self) -> np.ndarray:
        return self._np_times[: self._np_size]

    def _np_ch(self, index: int) -> np.ndarray:
        return self._np_buffers[index][: self._np_size]

    def append_sample(self, values: list[float], t_ms: float | None = None) -> None:
        """追加一帧；t_ms 用于 CSV 回放保留原始时间，实时数据仍按索引推导。"""
        if t_ms is None:
            t_ms = self.sample_index * self.dt_ms
        self.sample_index += 1
        self.times.append(float(t_ms))

        count = min(len(values), MAX_CHANNELS)
        self.channel_count = max(1, min(max(count, self.channel_count), MAX_CHANNELS))
        size = self._np_size
        if size >= self._np_cap:
            self._reserve_np(size + 1)
        for i in range(MAX_CHANNELS):
            if i < count:
                value = float(values[i])
            else:
                value = self.buffers[i][-1] if self.buffers[i] else 0.0
            self.buffers[i].append(value)
            self._np_buffers[i][size] = value
        self._np_times[size] = float(t_ms)
        self._np_size = size + 1
        if not self.has_data and hasattr(self, "hint"):
            self.hint.hide()  # 首帧到达后立即隐藏「等待数据…」
        self.has_data = True

    def clear_data(self) -> None:
        self.times.clear()
        for buf in self.buffers:
            buf.clear()
        self._np_times = np.empty(0, dtype=float)
        self._np_buffers = [np.empty(0, dtype=float) for _ in range(MAX_CHANNELS)]
        self._np_size = 0
        self._np_cap = 0
        self.sample_index = 0
        self.has_data = False
        self._x = None
        self._ys = [None] * MAX_CHANNELS
        self._y_range = None
        self._x_range = None
        for curve in self.curves:
            curve.setData([], [])
        self._filled = [False] * MAX_CHANNELS
        self._drawn = False
        self._hide_cursor_readout()
        self._diff_times = [None, None]
        self._last_mouse_time = None
        self._hide_diff_lines()
        self.diffMeasured.emit({"active": self.diff_mode, "a": None, "b": None})
        self.fft_summary.hide()
        self._place_watermark()

    def set_dt(self, dt_ms: float) -> None:
        self.dt_ms = max(0.001, float(dt_ms))

    def set_display_points(self, points: int) -> None:
        self.display_points = max(100, int(points))

    # ---------- 通道 ----------
    def set_visible(self, index: int, visible: bool) -> None:
        if 0 <= index < MAX_CHANNELS:
            self.visible[index] = bool(visible)
            self.curves[index].setVisible(self.visible[index])

    def set_channel_count(self, count: int) -> None:
        count = max(0, min(int(count), MAX_CHANNELS))
        if count != self.channel_count:
            self.channel_count = count
            self._legend_key = None

    def set_channel_color(self, index: int, color: str) -> None:
        if 0 <= index < MAX_CHANNELS:
            self._colors[index] = color
            self.curves[index].setPen(pg.mkPen(color, width=1.6))
            self._legend_key = None

    def set_channel_name(self, index: int, name: str) -> None:
        if 0 <= index < MAX_CHANNELS and self.channel_names[index] != name:
            self.channel_names[index] = name
            self._legend_key = None

    def set_inspect_mode(self, enabled: bool) -> None:
        """暂停即进入检查模式：可用十字读数，但默认不显示游标；运行时彻底隐藏。"""
        enabled = bool(enabled)
        if self.inspect_mode == enabled:
            return
        self.inspect_mode = enabled
        if enabled:
            self._readout.raise_()
        else:
            self.set_diff_mode(False)

    def set_inspect_range(self, start_ms: float, end_ms: float) -> None:
        """直接指定 A / B 游标范围（模拟阶跃模式自动对准最近一次阶跃）。"""
        if not self.inspect_mode:
            return
        self._diff_times = [float(start_ms), float(end_ms)]
        self._update_diff_readout()

    # ---------- 时域 / FFT ----------
    def _fft_y_label(self) -> str:
        return FFT_SCALES.get(str(self.fft_settings.get("scale", "percent")), "相对基波 (%)")

    def set_plot_mode(self, mode: str) -> None:
        mode = "fft" if mode == "fft" else "time"
        if mode == self.plot_mode:
            return
        self.plot_mode = mode
        self._y_range = None
        self._x_range = None
        self._x = None
        self._ys = [None] * MAX_CHANNELS
        self._hide_cursor_readout()
        plot = self.getPlotItem()
        plot.setLabel("bottom", "频率 / Hz" if mode == "fft" else "时间 / ms")
        plot.setLabel("left", self._fft_y_label() if mode == "fft" else "")
        for axis_name in ("left", "bottom"):
            axis = plot.getAxis(axis_name)
            if hasattr(axis, "label"):
                axis.label.setDefaultTextColor(QColor(self._palette["tick"]))
        self.fft_summary.setVisible(mode == "fft")
        self.refresh()

    def set_fft_window(self, window: str) -> None:
        if window not in FFT_WINDOWS:
            return
        self.fft_settings["window"] = window
        if self.plot_mode == "fft":
            self.refresh()

    def set_fft_scale(self, scale: str) -> None:
        if scale not in FFT_SCALES:
            return
        self.fft_settings["scale"] = scale
        self._y_range = None
        self._x_range = None
        if self.plot_mode == "fft":
            self.getPlotItem().setLabel("left", self._fft_y_label())
            self.refresh()

    def set_fft_size(self, size: int) -> None:
        self.fft_settings["fft_size"] = max(0, int(size))
        if self.plot_mode == "fft":
            self.refresh()

    # ---------- Auto ----------
    def set_auto_scale(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled:
            # 与双击波形一致：即使当前已是 Auto，也重置手动缩放/平移状态
            self.auto_scale = True
            self.follow_latest = True
            self._follow_span_ms = None
            self._last_manual_span = None
            self._y_range = None
            self._x_range = None
            self._last_draw_fingerprint = None
            self.refresh()
            return
        if not self.auto_scale:
            return
        self.auto_scale = False
        self._y_range = None
        self._x_range = None

    def _on_manual_range(self, *_args) -> None:
        """滚轮缩放只改窗口宽度、继续跟随；拖动平移才真正解冻 X 视图。"""
        (x0, x1), _ = self.getPlotItem().getViewBox().viewRange()
        span = x1 - x0
        is_zoom = self._last_manual_span is None or abs(span - self._last_manual_span) > 1e-6
        self._last_manual_span = span
        if is_zoom:
            self._follow_span_ms = span
            self.follow_latest = True
        else:
            self.follow_latest = False
        if self.auto_scale:
            self.auto_scale = False
            self._y_range = None
            self.autoScaleRequested.emit(False)
        # 视图已由滚轮/拖动改变，缓存当前范围，后续刷新不必重复 setXRange
        self._x_range = (x0, x1)
        # 缩放/平移后立刻按新视窗重绘，暂停时也能看到更新
        self.refresh()

    # ---------- 绘制 ----------
    def _view_indices(self, times: np.ndarray) -> np.ndarray:
        """只取当前视窗需要的采样点，避免把整段历史交给 pyqtgraph。

        Auto / 滚轮跟随按最新窗口取数；手动平移后按 ViewBox 的实际范围取数。
        """
        n = int(times.size)
        if n <= 0:
            return np.empty(0, dtype=int)
        if self.plot_mode == "fft":
            size = min(n, max(8, int(self.fft_settings.get("fft_size") or 4096)))
            return np.arange(n - size, n, dtype=int)

        if self.auto_scale:
            size = min(n, max(2, int(self.display_points)))
            i0, i1 = n - size, n
        elif self.follow_latest and self._follow_span_ms:
            x1 = float(times[-1])
            i0 = int(np.searchsorted(times, x1 - float(self._follow_span_ms), side="left"))
            i1 = n
        else:
            (vx0, vx1), _ = self.getPlotItem().getViewBox().viewRange()
            base = float(times[0])
            i0 = int(np.searchsorted(times, base + float(vx0), side="left"))
            i1 = int(np.searchsorted(times, base + float(vx1), side="right"))
            i0 = max(0, min(i0, n - 1))
            i1 = max(i0 + 1, min(i1, n))

        # 每个像素约 2 个点即可画平滑曲线；大视窗按预算抽样，小视窗保留全部细节
        budget = max(1200, min(8000, int(self.width() * 2.5)))
        count = i1 - i0
        if count <= budget:
            return np.arange(i0, i1, dtype=int)
        stride = int(math.ceil(count / budget))
        indices = np.arange(i0, i1, stride, dtype=int)
        if indices[-1] != i1 - 1:
            indices = np.append(indices, i1 - 1)
        return indices

    def refresh(self) -> None:
        n = self._np_size
        if n == 0:
            if self._drawn:
                for curve in self.curves:
                    curve.setData([], [])
                self._filled = [False] * MAX_CHANNELS
                self._drawn = False
                self.legend.setVisible(False)
            self._x = None
            self._ys = [None] * MAX_CHANNELS
            self._hide_cursor_readout()
            self._hide_diff_lines()
            self.fft_summary.hide()
            self._place_watermark()
            self._last_draw_fingerprint = None
            return

        all_times = self._np_t()
        if all_times.size != n:
            all_times = np.fromiter(self.times, dtype=float, count=n)
        indices = self._view_indices(all_times)
        # 指纹包含视窗索引：缩放/平移后即使数据没变也会重绘
        fingerprint = (
            n, all_times[-1], self.plot_mode, self.channel_count,
            tuple(self.visible[: self.channel_count]),
            self.auto_scale, self.follow_latest, self._follow_span_ms,
            int(indices[0]), int(indices[-1]), int(indices.size),
        )
        if fingerprint == getattr(self, "_last_draw_fingerprint", None):
            return
        self._last_draw_fingerprint = fingerprint

        base = float(all_times[0])
        self._x_base_ms = base
        time_arr = all_times[indices]
        x = time_arr - base
        latest_x = float(all_times[-1] - base)

        arrays: list[np.ndarray | None] = [None] * MAX_CHANNELS
        was_filled = list(self._filled)
        for i in range(MAX_CHANNELS):
            buf = self.buffers[i]
            if i < self.channel_count and self.visible[i] and len(buf) >= n:
                all_values = self._np_ch(i)
                if all_values.size != n:
                    all_values = np.fromiter(buf, dtype=float, count=n)
                arrays[i] = all_values[indices]
                self._filled[i] = True
            else:
                self._filled[i] = False

        if self.plot_mode == "fft":
            self._draw_fft(time_arr, arrays)
            self._hide_diff_lines()
        else:
            drawn = False
            for i, y in enumerate(arrays):
                if y is None:
                    if was_filled[i]:
                        self.curves[i].setData([], [])
                    continue
                self.curves[i].setData(x, y)
                drawn = True
            self._x = x
            self._ys = arrays
            self._drawn = drawn
            self.fft_summary.hide()
            if self.auto_scale:
                self._fit_view(x, [a for a in arrays if a is not None])
            elif self.follow_latest and self._follow_span_ms:
                # 滚轮缩放后：保持用户设定的窗口宽度，右边缘继续跟随最新数据
                self._set_x_range(latest_x - self._follow_span_ms, latest_x)
            if self.diff_mode:
                self._update_diff_readout()

        self._rebuild_legend()

        # 数据刷新时低频同步鼠标读数；鼠标移动事件仍即时更新
        if (
            self._last_mouse is not None
            and self._readout.isVisible()
            and time.monotonic() - self._readout_refresh_at >= 0.02
        ):
            self._readout_refresh_at = time.monotonic()
            self._update_cursor_readout(self._last_mouse)

    def _draw_fft(self, times: np.ndarray, arrays: list[np.ndarray | None]) -> None:
        results: list[tuple[np.ndarray, np.ndarray, dict, float]] = []
        limit = float(self.fft_settings.get("display_max_hz", 0.0) or 0.0)
        for i, samples in enumerate(arrays):
            if samples is None:
                self.curves[i].setData([], [])
                arrays[i] = None
                continue
            result = _analyze_spectrum(times, samples, self.fft_settings)
            if result is None:
                self.curves[i].setData([], [])
                arrays[i] = None
                continue
            max_hz = limit or float(result["nyquist"])
            freqs = result["frequencies"]
            values = result["values"]
            visible = freqs <= max_hz
            fx, fy = freqs[visible], values[visible]
            self.curves[i].setData(fx, fy)
            arrays[i] = fy
            results.append((fx, fy, result, max_hz))

        self._ys = arrays
        if not results:
            self._x = None
            self._drawn = False
            self.fft_summary.hide()
            return

        self._x = results[0][0]
        self._drawn = True
        max_hz = max(item[3] for item in results)
        scale = str(self.fft_settings.get("scale", "percent"))
        if self.auto_scale:
            self.setXRange(0.0, max(max_hz, 1.0), padding=0.0)
            if scale == "dbc":
                self.setYRange(float(self.fft_settings.get("db_floor", -100.0)), 5.0, padding=0.0)
            else:
                finite = [float(np.max(item[1])) for item in results if item[1].size]
                top = max(finite) if finite else 1.0
                self.setYRange(0.0, max(top * 1.08, 1.0), padding=0.0)

        first = results[0][2]
        self.fft_summary.setText(
            f"FFT · {FFT_WINDOWS.get(str(self.fft_settings.get('window', 'hann')), 'Hann')} · "
            f"N={first['fft_size']} · Fs={first['sample_rate']:.0f}Hz · "
            f"Δf={first['resolution']:.2f}Hz · f0={first['fundamental_hz']:.2f}Hz"
        )
        self.fft_summary.setPos(10, 8)
        self.fft_summary.show()

    def _set_x_range(self, x0: float, x1: float) -> None:
        """X 范围变化很小时跳过 setXRange，避免每帧刷新坐标轴文字。"""
        span = max(abs(float(x1) - float(x0)), 1e-9)
        cached = self._x_range
        if cached is not None:
            tol = span * X_RANGE_TOL
            if abs(cached[0] - x0) <= tol and abs(cached[1] - x1) <= tol:
                return
        self._x_range = (float(x0), float(x1))
        self.setXRange(self._x_range[0], self._x_range[1], padding=0.0)

    def _fit_view(self, x: np.ndarray, arrays: list[np.ndarray]) -> None:
        """Auto：X 跟随最近一个显示窗口，Y 贴合可见数据并留 8% 边距。

        只把当前视窗的采样点交给曲线，窗口宽度由 display_points 决定，
        视图外的数据仍在缓冲里，双击 Auto 或拖动即可查看。
        """
        if x.size > self.display_points:
            x0 = float(x[-self.display_points])
        else:
            x0 = float(x[0])
        x1 = float(x[-1])
        if not math.isfinite(x0) or not math.isfinite(x1) or x1 - x0 <= 1e-9:
            x0, x1 = x0 - 1.0, x1 + 1.0
        self._set_x_range(x0, x1)

        if not arrays:
            return
        # arrays 已是当前视窗数据，不需要再按 display_points 重复切片
        ymin = min(float(np.min(a)) for a in arrays)
        ymax = max(float(np.max(a)) for a in arrays)
        if not math.isfinite(ymin) or not math.isfinite(ymax):
            return
        if ymax - ymin <= 1e-9:
            pad = max(abs(ymax) * 0.1, 1.0)
            ymin, ymax = ymin - pad, ymax + pad
        pad = (ymax - ymin) * 0.08
        target = (ymin - pad, ymax + pad)

        if self._y_range is None:
            self._y_range = target
        else:
            lo, hi = self._y_range
            span = max(hi - lo, 1e-9)
            # 刻度变化很小时不重设 Y 范围：setYRange 会刷新坐标轴文字，是每帧热点
            if (
                abs(target[0] - lo) < span * 0.02
                and abs(target[1] - hi) < span * 0.02
            ):
                return
            self._y_range = (
                lo + (target[0] - lo) * Y_SMOOTH,
                hi + (target[1] - hi) * Y_SMOOTH,
            )
        self.setYRange(self._y_range[0], self._y_range[1], padding=0.0)

    def _rebuild_legend(self) -> None:
        key = (
            self.channel_count,
            tuple(self.channel_names[: self.channel_count]),
        )
        if key == self._legend_key:
            return
        self._legend_key = key
        self.legend.clear()
        self._legend_curves.clear()
        for i in range(self.channel_count):
            self.legend.addItem(self.curves[i], self.channel_names[i])
            self._legend_curves[self.curves[i]] = i
        self.legend.setVisible(self.channel_count > 0)

    def _on_legend_sample_clicked(self, curve) -> None:
        """图例眼睛与右侧变量勾选等效：切换对应通道可见性。"""
        index = self._legend_curves.get(curve)
        if index is None:
            return
        visible = bool(curve.isVisible())
        self.visible[index] = visible
        self.refresh()
        self.visibilityChanged.emit(index, visible)

    def _place_watermark(self) -> None:
        vb = self.getPlotItem().getViewBox()
        center = vb.boundingRect().center()
        self.watermark.setPos(center)
        if hasattr(self, "hint"):
            self.hint.setPos(center.x(), center.y() + 44)
            self.hint.setVisible(not self.has_data)

    def time_span_ms(self) -> float:
        """可见窗口的时间跨度（只统计当前显示的点数）。"""
        n = self._np_size
        if n < 2:
            return 0.0
        shown = min(self.display_points, n)
        times = self._np_t()
        return abs(float(times[-1] - times[n - shown]))

    def total_points(self) -> int:
        return self._np_size

    # ---------- 十字游标 ----------
    def _update_cursor_readout(self, pos: QPointF) -> None:
        x = self._x
        if x is None or len(x) == 0 or self.channel_count == 0:
            self._hide_cursor_readout()
            return
        plot = self.getPlotItem()
        vb = plot.getViewBox()
        scene_pos = self.mapToScene(pos.toPoint())
        if not vb.sceneBoundingRect().contains(scene_pos):
            self._hide_cursor_readout()
            return

        view_pt = vb.mapSceneToView(scene_pos)
        index = int(np.searchsorted(x, view_pt.x()))
        index = max(0, min(index, len(x) - 1))
        if index > 0 and abs(x[index - 1] - view_pt.x()) < abs(x[index] - view_pt.x()):
            index -= 1

        rows: list[str] = []
        for ch in range(self.channel_count):
            ys = self._ys[ch]
            if ys is None or index >= len(ys):
                continue
            value = float(ys[index])
            rows.append(
                "<tr>"
                f"<td style='color:{self._colors[ch]}'>\u25cf</td>"
                f"<td style='padding-left:5px'>{self.channel_names[ch]}</td>"
                "<td align='right' style='padding-left:14px'>"
                f"{value:.6g}</td>"
                "</tr>"
            )
        if not rows:
            self._hide_cursor_readout()
            return

        self._vline.setPos(float(x[index]))
        self._hline.setPos(view_pt.y())
        self._vline.setVisible(True)
        self._hline.setVisible(True)

        axis_name = "f" if self.plot_mode == "fft" else "t"
        unit = "Hz" if self.plot_mode == "fft" else "ms"
        digits = ".2f" if self.plot_mode == "fft" else ".1f"
        html = (
            f"<div style='color:#93A2B5'>{axis_name} = "
            f"{float(x[index]):{digits}} {unit}</div>"
            "<table cellspacing='0' cellpadding='1'>"
            + "".join(rows)
            + "</table>"
        )
        if html != self._readout_html:
            self._readout.setText(html)
            self._readout.adjustSize()
            self._readout_html = html
        width = self._readout.width()
        height = self._readout.height()
        px = pos.x() + 16
        if px + width > self.viewport().width() - 6:
            px = max(6.0, pos.x() - width - 16)
        py = pos.y() + 14
        if py + height > self.viewport().height() - 6:
            py = max(6.0, pos.y() - height - 14)
        self._readout.move(int(px), int(py))
        self._readout.show()

    def _hide_cursor_readout(self) -> None:
        if not hasattr(self, "_readout"):
            return
        self._readout.hide()
        self._readout_html = ""
        self._vline.setVisible(False)
        self._hline.setVisible(False)

    # ---------- 测量游标 ----------
    def set_diff_mode(self, enabled: bool) -> None:
        self.diff_mode = bool(enabled)
        if self.diff_mode:
            self._hide_cursor_readout()
            self._update_diff_readout()
        else:
            self._diff_times = [None, None]
            self._pending_cursor = None
            self._hide_diff_lines()
            self.diffMeasured.emit({"active": False, "a": None, "b": None})
        self.update()

    def set_cursor_defaults(self) -> None:
        """C 键且从未设过游标时：A 放可见区左侧、B 放右侧固定位置。"""
        first, last = self._visible_time_bounds()
        if first is None or last is None:
            return
        span = last - first
        self._diff_times = [first + span * 0.15, first + span * 0.85]
        self._pending_cursor = None
        if not self.diff_mode:
            self.set_diff_mode(True)
        self._update_diff_readout()

    def begin_cursor_placement(self, index: int) -> None:
        """按 A/B 后进入等待点击放置状态（游标暂不出现）。"""
        if index not in (0, 1):
            return
        self._pending_cursor = index
        if not self.diff_mode:
            self.diff_mode = True
            self._hide_cursor_readout()
            self._update_diff_readout()

    def cursor_time_at_mouse(self) -> float | None:
        """鼠标所在位置对应的绝对时间（毫秒）；不在画布内返回 None。"""
        if self._last_mouse is None or self._x is None:
            return None
        vb = self.getPlotItem().getViewBox()
        scene_pos = self.mapToScene(self._last_mouse.toPoint())
        if not vb.sceneBoundingRect().contains(scene_pos):
            return None
        return float(vb.mapSceneToView(scene_pos).x()) + self._x_base_ms

    def cursor_time_for_shortcut(self) -> float | None:
        """快捷键落点：优先鼠标当前位置，否则用最近一次在波形内停留的时间。"""
        current = self.cursor_time_at_mouse()
        if current is not None:
            return current
        return self._last_mouse_time

    def set_cursor_at(self, index: int, abs_ms: float) -> None:
        """把 A(index=0) / B(index=1) 游标放到指定时间，并自动显示游标。"""
        if index not in (0, 1):
            return
        if not self.diff_mode:
            self.set_diff_mode(True)
        self._diff_times[index] = float(abs_ms)
        self._update_diff_readout()

    def _hide_diff_lines(self) -> None:
        if not hasattr(self, "_diff_a_line"):
            return
        self._syncing_diff_lines = True
        try:
            self._diff_a_line.setVisible(False)
            self._diff_b_line.setVisible(False)
        finally:
            self._syncing_diff_lines = False

    def _visible_time_bounds(self) -> tuple[float | None, float | None]:
        if not self._np_size:
            return None, None
        # 连续记录虽存完整历史，但游标/测量只对可见窗口操作
        shown = min(self.display_points, self._np_size)
        values = self._np_t()[self._np_size - shown :]
        if len(values) < 3:
            return float(values[0]), float(values[-1])
        margin = max(1, len(values) // 12)
        return float(values[margin]), float(values[-margin - 1])

    def _on_diff_line_dragged(self, index: int, line) -> None:
        if self._syncing_diff_lines or not self.diff_mode or self.plot_mode != "time":
            return
        self._diff_times[index] = float(line.value()) + self._x_base_ms
        self._update_diff_readout()

    def _index_for_time(self, abs_ms: float) -> int | None:
        x = self._x
        if x is None or len(x) == 0:
            return None
        target = float(abs_ms) - self._x_base_ms
        index = int(np.searchsorted(x, target))
        index = max(0, min(index, len(x) - 1))
        if index > 0 and abs(x[index - 1] - target) < abs(x[index] - target):
            index -= 1
        return index

    def series(self, max_points: int | None = None) -> dict:
        """返回原始时序缓冲，不经降采样；可限量用于分析。"""
        names = list(self.channel_names[: self.channel_count])
        if not self.times:
            return {"times": np.asarray([], dtype=float), "values": [], "names": names}
        times = self._np_t().copy()
        index = None
        if max_points and len(times) > max_points:
            index = np.linspace(0, len(times) - 1, max_points, dtype=int)
            times = times[index]
        values = []
        for channel in range(self.channel_count):
            array = self._np_ch(channel)
            values.append(array[index] if index is not None else array.copy())
        return {"times": times, "values": values, "names": names}

    def series_between(
        self, start_ms: float, end_ms: float, max_points: int = 60000
    ) -> dict:
        """按绝对时间取原始数据，供 PID 试验判定；只在点击时调用。"""
        names = list(self.channel_names[: self.channel_count])
        empty = {"times": np.asarray([], dtype=float), "values": [], "names": names}
        if not self.times or self.channel_count <= 0:
            return empty
        times = self._np_t()
        low = int(np.searchsorted(times, float(start_ms), side="left"))
        high = int(np.searchsorted(times, float(end_ms), side="right"))
        if high - low < 2:
            return empty
        index = np.arange(low, high)
        if max_points and index.size > max_points:
            index = index[np.linspace(0, index.size - 1, max_points, dtype=int)]
        values = [
            self._np_ch(channel)[index] for channel in range(self.channel_count)
        ]
        return {"times": times[index], "values": values, "names": names}

    def cursor_series(self) -> dict:
        """返回 A/B 游标之间的原始数据。"""
        names = list(self.channel_names[: self.channel_count])
        empty = {
            "times": np.asarray([], dtype=float),
            "values": [],
            "names": names,
            "a": None,
            "b": None,
            "cursor_active": False,
        }
        if (
            self.plot_mode != "time"
            or not self.times
            or self._diff_times[0] is None
            or self._diff_times[1] is None
        ):
            return empty
        all_times = self._np_t()
        start, end = sorted((float(self._diff_times[0]), float(self._diff_times[1])))
        indices = np.nonzero((all_times >= start) & (all_times <= end))[0]
        if indices.size < 2:
            return empty
        values = [
            self._np_ch(channel)[indices]
            for channel in range(self.channel_count)
        ]
        return {
            "times": all_times[indices],
            "values": values,
            "names": names,
            "a": start,
            "b": end,
            "cursor_active": True,
        }

    def measurement_data(self) -> dict | None:
        """供测量面板使用：返回 A/B 之间的原始时间与各通道数据。"""
        if self.plot_mode != "time" or not self.times:
            return None
        if self._diff_times[0] is None or self._diff_times[1] is None:
            return None
        times = self._np_t()
        start, end = sorted((float(self._diff_times[0]), float(self._diff_times[1])))
        indices = np.nonzero((times >= start) & (times <= end))[0]
        if indices.size < 2:
            return None
        values: dict[str, np.ndarray] = {}
        for ch in range(self.channel_count):
            values[self.channel_names[ch]] = self._np_ch(ch)[indices]
        return {
            "times": times[indices],
            "values": values,
            "a": start,
            "b": end,
        }

    def _update_diff_readout(self) -> None:
        info: dict = {
            "active": self.diff_mode,
            "a": self._diff_times[0],
            "b": self._diff_times[1],
            "dt_ms": 0.0,
            "names": [],
            "dvalues": [],
        }
        if not self.diff_mode or self.plot_mode != "time" or self._x is None:
            self._hide_diff_lines()
            self.diffMeasured.emit(info)
            return

        i0 = self._index_for_time(self._diff_times[0]) if self._diff_times[0] is not None else None
        i1 = self._index_for_time(self._diff_times[1]) if self._diff_times[1] is not None else None
        self._syncing_diff_lines = True
        try:
            if i0 is not None:
                self._diff_a_line.setPos(float(self._x[i0]))
                self._diff_a_line.setVisible(True)
                info["a"] = float(self._x[i0]) + self._x_base_ms
            else:
                self._diff_a_line.setVisible(False)
                info["a"] = None
            if i1 is not None:
                self._diff_b_line.setPos(float(self._x[i1]))
                self._diff_b_line.setVisible(True)
                info["b"] = float(self._x[i1]) + self._x_base_ms
            else:
                self._diff_b_line.setVisible(False)
                info["b"] = None
        finally:
            self._syncing_diff_lines = False

        if i0 is not None and i1 is not None:
            info["dt_ms"] = float(self._x[i1]) - float(self._x[i0])
            for ch in range(self.channel_count):
                ys = self._ys[ch]
                if ys is None or i0 >= len(ys) or i1 >= len(ys):
                    continue
                info["names"].append(self.channel_names[ch])
                info["dvalues"].append(float(ys[i1]) - float(ys[i0]))
        self.diffMeasured.emit(info)

    # ---------- 事件 ----------
    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        if not hasattr(self, "watermark"):
            return  # 基类 __init__ 期间就会触发一次 resizeEvent
        self._place_watermark()
        self._hide_cursor_readout()

    def _near_diff_line(self, ev) -> bool:
        if self._x is None or not self.diff_mode:
            return False
        vb = self.getPlotItem().getViewBox()
        click_scene = self.mapToScene(ev.position().toPoint())
        for line in (self._diff_a_line, self._diff_b_line):
            if not line.isVisible():
                continue
            line_scene = vb.mapViewToScene(QPointF(float(line.value()), 0.0))
            if abs(line_scene.x() - click_scene.x()) <= 10:
                return True
        return False

    def mousePressEvent(self, ev) -> None:
        self.activated.emit(self)
        if (
            ev.button() == Qt.LeftButton
            and self.diff_mode
            and self.plot_mode == "time"
            and not self._near_diff_line(ev)
        ):
            try:
                vb = self.getPlotItem().getViewBox()
                scene_pos = self.mapToScene(ev.position().toPoint())
                view_pos = vb.mapSceneToView(scene_pos)
                abs_ms = float(view_pos.x()) + self._x_base_ms
                index = self._pending_cursor if self._pending_cursor is not None else self._next_cursor
                self._diff_times[index] = abs_ms
                self._pending_cursor = None
                self._next_cursor = 1 - self._next_cursor
                self._update_diff_readout()
            except (AttributeError, TypeError, ValueError):
                pass
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev) -> None:
        super().mouseMoveEvent(ev)
        pos = ev.position()
        self._last_mouse = pos
        hovered = self.cursor_time_at_mouse()
        if hovered is not None:
            self._last_mouse_time = hovered
        if self.diff_mode:
            # 测量模式下由统计栏按钮和测量面板统一展示，不在画布上叠字
            return
        self._update_cursor_readout(pos)

    def leaveEvent(self, ev) -> None:
        self._last_mouse = None
        self._hide_cursor_readout()
        super().leaveEvent(ev)

    def mouseDoubleClickEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            self.auto_scale = True
            self.follow_latest = True
            self._follow_span_ms = None
            self._last_manual_span = None
            self._y_range = None
            self._x_range = None
            self.refresh()
            self.autoScaleRequested.emit(True)
            ev.accept()
            return
        super().mouseDoubleClickEvent(ev)

    def wheelEvent(self, ev) -> None:  # noqa: N802
        """普通滚轮只缩放纵轴；Ctrl + 滚轮只缩放横轴并继续跟随。"""
        delta = ev.angleDelta().y()
        if delta == 0:
            super().wheelEvent(ev)
            return

        vb = self.getPlotItem().getViewBox()
        view_pos = vb.mapSceneToView(self.mapToScene(ev.position().toPoint()))
        center = (float(view_pos.x()), float(view_pos.y()))
        factor = 0.85 if delta > 0 else 1.0 / 0.85

        if ev.modifiers() & Qt.ControlModifier:
            vb.scaleBy((factor, 1.0), center=center)
            (x0, x1), _ = vb.viewRange()
            span = x1 - x0
            self._follow_span_ms = span
            self._last_manual_span = span
            self.follow_latest = True
            self._x_range = (x0, x1)
        else:
            vb.scaleBy((1.0, factor), center=center)
            (x0, x1), (y0, y1) = vb.viewRange()
            self._y_range = (y0, y1)
            if self.follow_latest and self._follow_span_ms is None:
                self._follow_span_ms = x1 - x0

        self.auto_scale = False
        self.autoScaleRequested.emit(False)
        self.refresh()
        ev.accept()

    def contextMenuEvent(self, ev) -> None:
        self._hide_cursor_readout()
        self.contextMenuRequested.emit(ev.globalPos())
        ev.accept()
