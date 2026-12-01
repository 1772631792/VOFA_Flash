"""PID 调参：自动改 P/I/D 与设定值，判定响应质量，记录并比较找最优参数。"""

from __future__ import annotations

import csv
import io
import math
import time

import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QWidget,
)

from ..icons import icon
from .common import ICON_NEUTRAL, hbox, make_label, vbox

STATE_IDLE = "idle"
STATE_ARMED = "armed"
STATE_OK = "ok"
STATE_ERROR = "error"

AXES = ("P", "I", "D")


def _integral(y: np.ndarray, x: np.ndarray) -> float:
    if hasattr(np, "trapezoid"):
        return float(np.trapezoid(y, x))
    return float(np.trapz(y, x))


def _mad(values: np.ndarray) -> float:
    """中位绝对偏差，用来估计抖动而不被单个尖峰带偏。"""
    if len(values) < 2:
        return 0.0
    median = float(np.median(values))
    return float(1.4826 * np.median(np.abs(values - median)))


def find_step_index(
    setpoint: np.ndarray,
    fraction: float = 0.1,
    min_points: int = 12,
) -> tuple[int, float, float]:
    """找进入当前设定值平台的最近一次显著变化。

    逐点比较「前窗均值」与「后窗均值」，不再按固定步长抽样：
    抽样一旦跨过阶跃那一帧，旧实现就会漏判并退化成固定索引。
    """
    values = np.asarray(setpoint, dtype=float)
    count = len(values)
    if count < min_points:
        raise ValueError("采样点不足")
    window = max(2, min(count // 5, 50))
    if 2 * window >= count:
        window = max(2, count // 3)

    goal = float(np.median(values[-window:]))
    first = float(np.median(values[:window]))
    noise = max(_mad(np.diff(values[-window:])), 1e-9)
    scale = max(
        float(np.percentile(values, 95) - np.percentile(values, 5)),
        abs(goal - first),
        1e-6,
    )
    threshold = max(noise * 4.0, abs(fraction) * scale)
    tol = max(noise * 4.0, scale * 0.02)

    index = np.arange(window, count - window + 1)
    if index.size:
        centered = values - goal
        csum = np.concatenate(([0.0], np.cumsum(centered)))
        csq = np.concatenate(([0.0], np.cumsum(centered * centered)))
        pre_sum = csum[index] - csum[index - window]
        post_sum = csum[index + window] - csum[index]
        pre_mean = pre_sum / window
        post_mean = post_sum / window
        pre_var = (csq[index] - csq[index - window]) / window - pre_mean * pre_mean
        post_var = (csq[index + window] - csq[index]) / window - post_mean * post_mean
        delta = np.abs(pre_mean)
        ok = (
            (np.abs(post_mean) <= tol)
            & (np.sqrt(np.maximum(pre_var, 0.0)) <= tol)
            & (np.sqrt(np.maximum(post_var, 0.0)) <= tol)
            & (delta >= threshold)
        )
        if ok.any():
            best = int(np.argmax(np.where(ok, delta, -1.0)))
            baseline = goal + float(pre_mean[best])
            step_index = int(index[best])
            sign = float(np.sign(goal - baseline) or 1.0)
            start = max(0, step_index - window)
            end = min(count, step_index + window)
            crossed = np.flatnonzero(
                sign * (values[start:end] - baseline)
                >= abs(fraction) * abs(goal - baseline)
            )
            return (start + int(crossed[0]) if len(crossed) else step_index), baseline, goal

    if abs(goal - first) < threshold:
        raise ValueError("区间内没有设定值变化")
    # 退化路径：设定值是缓慢爬升时，从起点找第一次越过 10% 幅值的点
    amplitude = goal - first
    sign = float(np.sign(amplitude) or 1.0)
    crossed = np.flatnonzero(
        sign * (values - first) >= abs(fraction) * abs(amplitude)
    )
    step_index = int(crossed[0]) if len(crossed) else window
    return step_index, first, goal


def _causal_mean(values: np.ndarray, window: int) -> np.ndarray:
    """因果滑动平均：窗口只向过去取，末端不会被补零拉低。"""
    window = max(1, int(window))
    if window <= 1 or values.size <= 1:
        return values
    cs = np.cumsum(np.concatenate(([0.0], values)))
    idx = np.arange(1, values.size + 1)
    start = np.maximum(0, idx - window)
    return (cs[idx] - cs[start]) / (idx - start)


def evaluate_trial(
    times,
    setpoint,
    feedback,
    target: float | None = None,
    band_pct: float = 2.0,
    min_points: int = 12,
    initial_value: float | None = None,
) -> dict:
    """判定一轮试验：只分析本轮开始后设定值变化引起的反馈响应。

    setpoint 为 None 时使用 target（设定值滑块当前值）作为恒定目标，
    此时要求本轮反馈确实从别处运动到该目标；initial_value 可显式指定初值，
    自动寻优用它传入已知的基线设定值，避免窗口内没有基线数据时误判。
    """
    t = np.asarray(times, dtype=float)
    fb = np.asarray(feedback, dtype=float)
    sp = None if setpoint is None else np.asarray(setpoint, dtype=float)
    count = len(t)
    if count < min_points:
        raise ValueError("本轮数据不足，等波形跑一会儿再记录")
    if len(fb) != count or (sp is not None and len(sp) != count):
        raise ValueError("通道长度不一致")
    if not np.all(np.isfinite(t)) or not np.all(np.isfinite(fb)):
        raise ValueError("数据包含无效值")
    if sp is not None and not np.all(np.isfinite(sp)):
        raise ValueError("设定值通道包含无效值")
    if not np.all(np.diff(t) > 0):
        raise ValueError("时间戳不是递增的")

    if sp is not None:
        try:
            step_idx, _, goal = find_step_index(sp)
        except ValueError:
            raise ValueError("区间内没有检测到设定值变化") from None
        pre = fb[:step_idx]
        initial = (
            float(np.median(pre))
            if pre.size
            else float(np.median(fb[: max(1, min(5, count))]))
        )
        if step_idx < max(2, int(count * 0.02)):
            raise ValueError("设定值变化太早，缺少阶跃前的基线数据")
        step_time = float(t[step_idx])
    else:
        if target is None:
            raise ValueError("未绑定设定值：请绑定目标滑块或设定值通道")
        step_idx = 0
        goal = float(target)
        head = fb[: max(3, int(count * 0.05))]
        initial = float(np.median(head)) if head.size else float(fb[0])
        if initial_value is not None:
            initial = float(initial_value)
        step_time = float(t[0])

    tr = (t[step_idx:] - t[step_idx]) / 1000.0
    post_fb = fb[step_idx:]
    sign = float(np.sign(goal - initial) or 1.0)
    amplitude = abs(goal - initial)
    if amplitude < 1e-9:
        raise ValueError("设定值与当前测量值相同，无法判定")
    if tr[-1] < 0.02:
        raise ValueError("阶跃后数据太短，等波形跑完再记录")

    overshoot = max(0.0, float(np.max(sign * (post_fb - goal)) / amplitude * 100.0))
    projection = sign * (post_fb - initial)
    crossings: list[float] = []
    for frac in (0.1, 0.9):
        found = np.flatnonzero(projection >= frac * amplitude)
        crossings.append(float(tr[found[0]]) if len(found) else float("nan"))
    rise = (
        crossings[1] - crossings[0]
        if all(math.isfinite(x) for x in crossings)
        else float("nan")
    )

    err = goal - post_fb
    # 测量噪声会周期性顶破稳定带，判定前按 50ms 做因果滑动平均；
    # 因果窗口只向过去取，末端不会被补零拉低，避免误判成提前稳定。
    dt_ms = float(np.median(np.diff(t))) if count > 1 else 1.0
    smooth = max(1, min(400, int(round(50.0 / max(dt_ms, 1e-6)))))
    err_judge = _causal_mean(err, smooth)
    band = amplitude * max(band_pct, 0.01) / 100.0
    bad = np.flatnonzero(np.abs(err_judge) > band)
    settle_idx = int(bad[-1] + 1) if len(bad) else 0
    settling = float(tr[settle_idx]) if settle_idx < len(tr) else float("nan")
    stable = math.isfinite(settling) and (tr[-1] - settling) >= max(
        0.3, tr[-1] * 0.05
    )

    tail_start = max(1, int(len(tr) * 2 / 3))
    tail = slice(tail_start, None)
    steady_error = float(np.mean(np.abs(err_judge[tail])))
    steady_pct = steady_error / amplitude * 100.0
    iae = _integral(np.abs(err), tr)
    iae_pct = iae / amplitude * 100.0
    moved = np.flatnonzero(projection >= amplitude * 0.02)
    delay = float(tr[moved[0]]) if len(moved) else float("nan")

    return {
        "initial": initial,
        "goal": goal,
        "amplitude": amplitude,
        "step_time_ms": step_time,
        "rise_s": rise,
        "settling_s": settling,
        "overshoot_pct": overshoot,
        "steady_error": steady_error,
        "steady_pct": steady_pct,
        "iae": iae,
        "iae_pct": iae_pct,
        "delay_s": delay,
        "stable": stable,
        "duration_s": float(tr[-1]),
        "n": int(count - step_idx),
    }


def trial_reason(
    metrics: dict,
    max_overshoot: float,
    max_steady_pct: float,
) -> tuple[bool, str]:
    """按阈值判定一轮试验是否有效。"""
    if not metrics.get("stable"):
        return False, "未稳定"
    if float(metrics.get("overshoot_pct", 0.0)) > max_overshoot:
        return False, "超调超限"
    if float(metrics.get("steady_pct", 0.0)) > max_steady_pct:
        return False, "稳态偏差超限"
    return True, "有效"


def trial_score(
    metrics: dict,
    max_overshoot: float,
    max_steady_pct: float,
) -> float:
    """绝对评分 0~100，不依赖同批记录，自动寻优可以直接用它比较两轮。

    超调、稳态偏差按「实际值 / 阈值」计，调节与上升时间按本轮窗口占比计，
    未稳定额外加罚；分数对指标单调，越接近 100 越好。
    """
    duration = max(float(metrics.get("duration_s") or 0.0), 0.2)
    overshoot = max(float(metrics.get("overshoot_pct", 0.0)), 0.0)
    steady = max(float(metrics.get("steady_pct", 0.0)), 0.0)
    settling = metrics.get("settling_s")
    rise = metrics.get("rise_s")
    settle_ratio = (
        float(settling) / duration
        if settling is not None and math.isfinite(float(settling))
        else 1.0
    )
    rise_ratio = (
        float(rise) / duration
        if rise is not None and math.isfinite(float(rise))
        else 1.0
    )
    cost = (
        overshoot / max(max_overshoot, 1e-6)
        + steady / max(max_steady_pct, 1e-6)
        + 0.6 * max(settle_ratio, 0.0)
        + 0.3 * max(rise_ratio, 0.0)
    )
    if not metrics.get("stable"):
        cost += 0.6
    return 100.0 * math.exp(-cost / 2.5)


class PidTuningCard(QFrame):
    """PID 调参卡片：自动循环改设定值与 P/I/D，比较评分找出最优参数。

    卡片只保留「自动寻优」一个按钮；双击卡片打开设置与记录表。
    """

    closed = Signal(object)
    floatRequested = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.title_text = "PID 调参"
        self.setObjectName("displayCard")
        self.slider_setpoint: str | None = None
        self.slider_p: str | None = None
        self.slider_i: str | None = None
        self.slider_d: str | None = None
        self.measure_channel: int | None = None
        self.return_setpoint_channel: int | None = None
        self.band_pct = 2.0
        self.max_overshoot = 20.0
        self.max_steady_pct = 2.0

        self.trials: list[dict] = []
        self.best: dict | None = None

        self._slider_options: list[str] = []
        self._channel_names: list[str] = []
        self._series: dict | None = None
        self._now: float | None = None
        self._paused = False
        self._start_params: dict[str, float | None] = {}
        self._loader = None
        self._dark = False
        self._state = "就绪 · 先绑定测量通道"
        self._kind = STATE_IDLE
        self._color_kind = ""
        self._last_trial: dict | None = None
        self._last_error = ""

        self._specs_provider = None
        self._slider_writer = None
        self._auto_active = False
        self._auto_phase = ""
        self._auto_deadline = 0.0
        self._auto_start_ms: float | None = None
        self._auto_candidate: dict[str, float] = {}
        self._auto_params: dict[str, float] = {}
        self._auto_best_params: dict[str, float] = {}
        self._auto_best_key: tuple | None = None
        self._auto_tested: set[tuple] = set()
        self._auto_scale = 1.0
        self._auto_steps: dict[str, float] = {}
        self._auto_count = 0
        self._auto_settings: dict | None = None
        self._auto_last_now: float | None = None
        self._auto_progress_at = 0.0

        lay = vbox((10, 8, 10, 10), 6)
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

        self.status_label = QLabel(self._state)
        self.status_label.setObjectName("pidStatus")
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)

        self.hint_label = QLabel("双击卡片改阈值、看记录；点「自动寻优」自动循环改 P/I/D 与设定值。")
        self.hint_label.setObjectName("pidTrial")
        self.hint_label.setWordWrap(True)
        lay.addWidget(self.hint_label)

        lay.addWidget(make_label("绑定", "tinyMuted"))
        self.measure_combo = QComboBox()
        self.measure_combo.setObjectName("axisBind")
        self.measure_combo.setToolTip("被控量的反馈通道，必需")
        lay.addLayout(self._row("测量", self.measure_combo))
        self.return_setpoint_combo = QComboBox()
        self.return_setpoint_combo.setObjectName("axisBind")
        self.return_setpoint_combo.setToolTip(
            "设备回传的设定值通道；不绑定时用目标滑块的当前值"
        )
        lay.addLayout(self._row("设定回传", self.return_setpoint_combo))
        self.slider_setpoint_combo = QComboBox()
        self.slider_setpoint_combo.setObjectName("axisBind")
        self.slider_setpoint_combo.setToolTip("控制设定值的滑动条，记录参数时一并保存")
        lay.addLayout(self._row("目标滑块", self.slider_setpoint_combo))
        self.slider_p_combo = QComboBox()
        self.slider_p_combo.setObjectName("axisBind")
        lay.addLayout(self._row("P", self.slider_p_combo))
        self.slider_i_combo = QComboBox()
        self.slider_i_combo.setObjectName("axisBind")
        lay.addLayout(self._row("I", self.slider_i_combo))
        self.slider_d_combo = QComboBox()
        self.slider_d_combo.setObjectName("axisBind")
        lay.addLayout(self._row("D", self.slider_d_combo))

        for combo in (
            self.measure_combo,
            self.return_setpoint_combo,
            self.slider_setpoint_combo,
            self.slider_p_combo,
            self.slider_i_combo,
            self.slider_d_combo,
        ):
            combo.currentIndexChanged.connect(self._on_binding_changed)

        self.trial_label = QLabel("未记录")
        self.trial_label.setObjectName("pidTrial")
        self.trial_label.setWordWrap(True)
        lay.addWidget(self.trial_label)

        self.result_label = QLabel("双击卡片打开设置与记录表")
        self.result_label.setObjectName("pidResult")
        self.result_label.setWordWrap(True)
        lay.addWidget(self.result_label)

        self.auto_btn = QPushButton("自动寻优")
        self.auto_btn.setObjectName("pidAuto")
        self.auto_btn.setToolTip(
            "自动写入 P/I/D 与设定值，逐轮比较后找出最优参数；双击卡片可改阈值、看记录"
        )
        self.auto_btn.setFixedHeight(28)
        self.auto_btn.clicked.connect(self.toggle_auto)
        lay.addWidget(self.auto_btn)

        self.setLayout(lay)
        self._refresh_bind_options()
        self._refresh_labels()

    # ---------- 基础 ----------
    @staticmethod
    def _row(title: str, widget: QWidget, width: int = 58) -> object:
        row = hbox(spacing=6)
        label = make_label(title)
        label.setFixedWidth(width)
        row.addWidget(label)
        row.addWidget(widget, 1)
        return row

    @staticmethod
    def _set_combo(combo: QComboBox, value: str | int | None) -> None:
        combo.blockSignals(True)
        combo.setCurrentIndex(max(0, combo.findData(value)))
        combo.blockSignals(False)

    def set_series_loader(self, loader) -> None:
        """按需拉取指定时间段的原始数据，避免每帧复制整个缓冲。"""
        self._loader = loader

    def _refresh_bind_options(self) -> None:
        for combo, value in (
            (self.slider_setpoint_combo, self.slider_setpoint),
            (self.slider_p_combo, self.slider_p),
            (self.slider_i_combo, self.slider_i),
            (self.slider_d_combo, self.slider_d),
        ):
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("不绑定", None)
            for title in self._slider_options:
                combo.addItem(title, title)
            self._set_combo(combo, value)
            combo.blockSignals(False)
        for combo, value in (
            (self.measure_combo, self.measure_channel),
            (self.return_setpoint_combo, self.return_setpoint_channel),
        ):
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("不绑定", None)
            for index, name in enumerate(self._channel_names):
                combo.addItem(f"{index} · {name}", index)
            self._set_combo(combo, value)
            combo.blockSignals(False)
        self._sync_bindings()

    def _sync_bindings(self) -> None:
        """绑定以控件当前项为准，避免列表刷新后字段与界面不一致。"""
        self.slider_setpoint = self.slider_setpoint_combo.currentData()
        self.slider_p = self.slider_p_combo.currentData()
        self.slider_i = self.slider_i_combo.currentData()
        self.slider_d = self.slider_d_combo.currentData()
        measure = self.measure_combo.currentData()
        setpoint = self.return_setpoint_combo.currentData()
        self.measure_channel = (
            int(measure)
            if measure is not None and int(measure) < len(self._channel_names)
            else None
        )
        self.return_setpoint_channel = (
            int(setpoint)
            if setpoint is not None and int(setpoint) < len(self._channel_names)
            else None
        )

    def _on_binding_changed(self) -> None:
        self._sync_bindings()
        if self._kind == STATE_ERROR and not self._auto_active:
            self._state = "就绪 · 先绑定测量通道"
            self._kind = STATE_IDLE
        self._refresh_labels()

    # ---------- 数据 ----------
    def update_data(self, count: int, names: list[str], values: list[float]) -> None:
        """逐帧数值由 update_series 提供；保留接口以兼容显示控件面板。"""

    def set_dark(self, dark: bool) -> None:
        self._dark = bool(dark)

    def update_series(self, data: dict) -> None:
        self._series = data
        prev_now = self._now
        self._now = data.get("now")
        self._paused = bool(data.get("paused", False))
        old_sliders = self._slider_options
        old_channels = self._channel_names
        self._slider_options = list(data.get("sliders", {}).keys())
        self._channel_names = list(data.get("names", []))
        if self._slider_options != old_sliders or self._channel_names != old_channels:
            self._refresh_bind_options()
        if (
            self._now is not None
            and prev_now is not None
            and self._now < prev_now - 1e-6
        ):
            if self._auto_active:
                self._auto_stop("数据已重置 · 自动寻优停止", STATE_ERROR)
            return
        if self._auto_active:
            self._auto_tick()
        elif not self.trials:
            self._refresh_labels()

    def _load_series(self, start_ms: float, end_ms: float) -> dict:
        if self._loader is not None:
            try:
                data = self._loader(start_ms, end_ms) or {}
            except Exception:  # 数据源异常不应打断卡片
                data = {}
            if len(data.get("times", [])) >= 2:
                return data
        data = self._series or {}
        times = np.asarray(data.get("times", []), dtype=float)
        if not times.size:
            return {"times": times, "values": [], "names": list(self._channel_names)}
        mask = (times >= start_ms) & (times <= end_ms)
        values = [
            np.asarray(array, dtype=float)[mask] for array in data.get("values", [])
        ]
        return {
            "times": times[mask],
            "values": values,
            "names": list(data.get("names", self._channel_names)),
        }

    # ---------- 试验流程 ----------
    def _fail(self, message: str) -> None:
        self._state = message
        self._kind = STATE_ERROR
        self._refresh_labels()

    def _evaluate_window(self, start_ms: float, end_ms: float) -> dict | None:
        """判定 start_ms→end_ms 这一段，成功则写入记录并返回本轮。"""

        def fail(message: str) -> None:
            self._last_error = message
            return None

        if self.measure_channel is None:
            return fail("未绑定测量通道")

        data = self._load_series(start_ms, end_ms)
        times = np.asarray(data.get("times", []), dtype=float)
        if times.size < 12:
            return fail("本轮数据不足，等波形跑一会儿再记录")
        values = data.get("values", [])
        if self.measure_channel >= len(values):
            return fail("测量通道已失效，请重新绑定")
        feedback = np.asarray(values[self.measure_channel], dtype=float)

        settings = self._auto_settings
        if not settings:
            return fail("自动寻优参数丢失，请重新开始")
        # 基线/目标由程序写入，直接用已知值，不再依赖阶跃检测
        target = float(settings.get("target_sp", 0.0))
        initial_value = float(settings.get("base_sp", 0.0))

        try:
            metrics = evaluate_trial(
                times,
                None,
                feedback,
                target=target,
                band_pct=self.band_pct,
                initial_value=initial_value,
            )
        except ValueError as exc:
            return fail(str(exc))

        trial = {
            "seq": len(self.trials) + 1,
            "P": self._start_params.get("P"),
            "I": self._start_params.get("I"),
            "D": self._start_params.get("D"),
            "target": metrics["goal"],
            "source": "自动寻优",
            "start_ms": start_ms,
            "end_ms": end_ms,
            "metrics": metrics,
            "flag": "",
            "valid": False,
            "reason": "",
            "score": None,
        }
        self.trials.append(trial)
        self._last_trial = trial
        self.rescore()
        return trial

    # ---------- 自动寻优 ----------
    def set_slider_io(self, specs_provider, writer) -> None:
        """读取滑块量程并写入参数；由显示控件面板注入。"""
        self._specs_provider = specs_provider
        self._slider_writer = writer

    def _slider_specs(self) -> dict:
        if self._specs_provider is None:
            return {}
        try:
            return dict(self._specs_provider() or {})
        except Exception:
            return {}

    def _write_slider(self, title: str | None, value: float) -> bool:
        if self._slider_writer is None or not title:
            return False
        try:
            return bool(self._slider_writer(title, float(value)))
        except Exception:
            return False

    def _auto_ready(self) -> bool:
        if self.measure_channel is None:
            self._fail("自动寻优需要先绑定测量通道")
            return False
        if None in (self.slider_p, self.slider_i, self.slider_d):
            self._fail("自动寻优需要绑定 P / I / D 三个滑块")
            return False
        if self.slider_setpoint is None:
            self._fail("自动寻优需要绑定目标滑块")
            return False
        if self._specs_provider is None or self._slider_writer is None:
            self._fail("当前界面不支持自动写入滑块")
            return False
        if self._now is None:
            self._fail("暂无波形数据")
            return False
        if self._paused:
            self._fail("波形已暂停 · 继续采集后再寻优")
            return False
        return True

    def toggle_auto(self) -> None:
        if self._auto_active:
            self._auto_stop("自动寻优已停止", STATE_IDLE)
            return
        if not self._auto_ready():
            return
        dialog = PidAutoDialog(self, self.window())
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._start_auto(dialog.settings())

    def _start_auto(self, settings: dict) -> None:
        specs = self._slider_specs()
        base_params: dict[str, float] = {}
        self._auto_steps = {}
        for axis, title in (
            ("P", self.slider_p),
            ("I", self.slider_i),
            ("D", self.slider_d),
        ):
            value = float(settings.get(f"start_{axis}", 0.0))
            spec = specs.get(title or "", {})
            if spec:
                value = float(spec.get("value", value))
                low = float(spec.get("min", value))
                high = float(spec.get("max", value))
                step = abs(float(spec.get("step", 0.0)))
            else:
                low, high, step = 0.0, 1e9, 0.0
            value = min(max(value, low), high)
            base_params[axis] = value
            span = max(high - low, 1e-9)
            step_size = max(
                abs(value) * float(settings.get("step_pct", 25.0)) / 100.0,
                span * 0.03,
                step * 2.0,
                1e-6,
            )
            self._auto_steps[axis] = min(step_size, span * 0.5)

        self._auto_settings = dict(settings)
        self._auto_count = 0
        self._auto_scale = 1.0
        self._auto_tested = set()
        self._auto_best_params = dict(base_params)
        self._auto_best_key = None
        self._auto_candidate = dict(base_params)
        self._auto_tested.add(self._param_key(base_params))
        self._auto_active = True
        self._auto_phase = "settle"
        self._auto_deadline = 0.0
        self._auto_start_ms = None
        self._auto_last_now = None
        self._auto_progress_at = time.monotonic()
        self._start_params = {}
        self._apply_auto_candidate(base_params)
        if not self._auto_active:
            return
        self._auto_deadline = float(self._now) + float(
            settings.get("settle_s", 4.0)
        ) * 1000.0
        self._state = "自动寻优中 · 回到基线静置"
        self._kind = STATE_ARMED
        self._set_auto_style(True)
        self._set_controls_locked(True)
        self._refresh_labels()

    def _apply_auto_candidate(self, params: dict) -> None:
        self._auto_candidate = dict(params)
        self._auto_params = dict(params)
        self._start_params = dict(params)
        for axis, title in (
            ("P", self.slider_p),
            ("I", self.slider_i),
            ("D", self.slider_d),
        ):
            if not self._write_slider(title, params[axis]):
                self._auto_stop("写入 P/I/D 滑块失败", STATE_ERROR)
                return
        settings = self._auto_settings or {}
        if not self._write_slider(self.slider_setpoint, settings.get("base_sp", 0.0)):
            self._auto_stop("写入基线设定值失败", STATE_ERROR)

    def _auto_tick(self) -> None:
        if not self._auto_active:
            return
        if self._now is None:
            self._auto_stop("自动寻优中断 · 暂无数据", STATE_ERROR)
            return
        if self._now != self._auto_last_now:
            self._auto_last_now = self._now
            self._auto_progress_at = time.monotonic()
        elif not self._paused and time.monotonic() - self._auto_progress_at > 5.0:
            self._auto_stop("数据中断 · 自动寻优停止", STATE_ERROR)
            return
        if self._paused:
            self._refresh_labels()
            return
        if self._auto_phase == "settle":
            if self._now >= self._auto_deadline:
                self._begin_auto_step()
        elif self._auto_phase == "step":
            if self._now >= self._auto_deadline:
                self._finish_auto_trial()
        self._refresh_labels()

    def _begin_auto_step(self) -> None:
        settings = self._auto_settings or {}
        self._auto_start_ms = float(self._now)
        self._auto_params = dict(self._auto_candidate)
        self._start_params = dict(self._auto_candidate)
        if not self._write_slider(
            self.slider_setpoint, settings.get("target_sp", 0.0)
        ):
            self._auto_stop("写入目标设定值失败", STATE_ERROR)
            return
        self._auto_phase = "step"
        self._auto_deadline = float(self._now) + float(
            settings.get("observe_s", 4.0)
        ) * 1000.0
        self._state = "自动寻优中 · 阶跃观察"

    def _finish_auto_trial(self) -> None:
        start = self._auto_start_ms
        self._auto_start_ms = None
        if start is None:
            self._auto_stop("自动寻优中断 · 试验起点丢失", STATE_ERROR)
            return
        trial = self._evaluate_window(start, float(self._now))
        if trial is None:
            self._auto_stop(
                f"自动寻优中断 · {self._last_error or '判定失败'}", STATE_ERROR
            )
            return
        self._auto_count += 1
        score = trial["score"] if trial["score"] is not None else -1.0
        key = (bool(trial["valid"]), float(score))
        if self._auto_best_key is None or key > self._auto_best_key:
            self._auto_best_key = key
            self._auto_best_params = dict(self._auto_params)

        settings = self._auto_settings or {}
        target_score = float(settings.get("target_score", 0.0))
        if target_score > 0 and trial["valid"] and score >= target_score:
            self._auto_stop("达到目标评分", STATE_OK)
            return
        if self._auto_count >= int(settings.get("max_trials", 18)):
            self._auto_stop("达到最大轮数", STATE_OK)
            return
        candidate = self._next_candidate()
        if candidate is None:
            self._auto_stop("参数已收敛", STATE_OK)
            return
        self._apply_auto_candidate(candidate)
        if not self._auto_active:
            return
        self._auto_phase = "settle"
        self._auto_deadline = float(self._now) + float(
            settings.get("settle_s", 4.0)
        ) * 1000.0
        self._state = "自动寻优中 · 回到基线静置"

    def _next_candidate(self) -> dict | None:
        for _ in range(24):
            if self._auto_scale < 0.08:
                return None
            for axis in AXES:
                for sign in (1.0, -1.0):
                    candidate = self._neighbor(self._auto_best_params, axis, sign)
                    if candidate is None:
                        continue
                    if self._param_key(candidate) in self._auto_tested:
                        continue
                    self._auto_tested.add(self._param_key(candidate))
                    return candidate
            self._auto_scale *= 0.5
        return None

    def _neighbor(
        self, base: dict[str, float], axis: str, sign: float
    ) -> dict[str, float] | None:
        title = {
            "P": self.slider_p,
            "I": self.slider_i,
            "D": self.slider_d,
        }[axis]
        spec = self._slider_specs().get(title or "", {})
        low = float(spec.get("min", -1e9))
        high = float(spec.get("max", 1e9))
        value = base[axis] + sign * self._auto_steps.get(axis, 0.0) * self._auto_scale
        value = min(max(value, low), high)
        decimals = int(spec.get("decimals", 4))
        value = round(value, max(0, min(decimals, 6)))
        if abs(value - base[axis]) <= 1e-12:
            return None
        candidate = dict(base)
        candidate[axis] = value
        return candidate

    @staticmethod
    def _param_key(params: dict[str, float]) -> tuple:
        return tuple(round(float(params[axis]), 9) for axis in AXES)

    def _auto_stop(self, message: str, kind: str) -> None:
        was_best = self._auto_best_params if kind == STATE_OK else {}
        self._auto_active = False
        self._auto_phase = ""
        self._auto_start_ms = None
        self._auto_last_now = None
        self._start_params = {}
        self._auto_count = 0
        self._set_auto_style(False)
        self._set_controls_locked(False)
        if was_best:
            # 结束时把最优参数写回设备，而不是停在最后一个试探点
            for axis, title in (
                ("P", self.slider_p),
                ("I", self.slider_i),
                ("D", self.slider_d),
            ):
                self._write_slider(title, was_best[axis])
        best = self._auto_best_params
        if kind == STATE_OK and best and self._auto_best_key is not None:
            message += (
                f" · P {self._fmt_param(best['P'])}"
                f" I {self._fmt_param(best['I'])}"
                f" D {self._fmt_param(best['D'])}"
                f" · 评分 {self._auto_best_key[1]:.1f}"
            )
        self._state = message
        self._kind = kind
        self._refresh_labels()

    def _set_auto_style(self, running: bool) -> None:
        self.auto_btn.setText("停止寻优" if running else "自动寻优")
        self.auto_btn.setProperty("running", "true" if running else "false")
        style = self.auto_btn.style()
        style.unpolish(self.auto_btn)
        style.polish(self.auto_btn)

    def _set_controls_locked(self, locked: bool) -> None:
        for combo in (
            self.measure_combo,
            self.return_setpoint_combo,
            self.slider_setpoint_combo,
            self.slider_p_combo,
            self.slider_i_combo,
            self.slider_d_combo,
        ):
            combo.setEnabled(not locked)

    def _refresh_auto_labels(self) -> None:
        settings = self._auto_settings or {}
        total = int(settings.get("max_trials", 18))
        params = self._auto_candidate
        head = f"自动寻优 {self._auto_count + 1}/{total}"
        if self._paused:
            self._state = "自动寻优已暂停 · 波形暂停"
            self._kind = STATE_ERROR
        elif self._auto_phase == "settle":
            left = max(0.0, self._auto_deadline - (self._now or 0.0)) / 1000.0
            self._state = f"{head} · 基线静置 {left:.1f}s"
            self._kind = STATE_ARMED
        elif self._auto_phase == "step":
            left = max(0.0, self._auto_deadline - (self._now or 0.0)) / 1000.0
            self._state = f"{head} · 阶跃观察 {left:.1f}s"
            self._kind = STATE_ARMED
        color = "#2d7ef1" if not self._paused else "#c74b5c"
        if self._color_kind != ("auto", self._paused):
            self._color_kind = ("auto", self._paused)
            self.status_label.setStyleSheet(f"color: {color}; font-weight: 700;")
        self.status_label.setText(self._state)

        params_text = (
            f"P {self._fmt_param(params.get('P'))}"
            f" · I {self._fmt_param(params.get('I'))}"
            f" · D {self._fmt_param(params.get('D'))}"
        )
        best = self._auto_best_params
        if self._auto_best_key is not None and best:
            params_text += f" · 最优 P{self._fmt_param(best['P'])}"
        self._elided(self.trial_label, params_text)

        if self._last_trial is not None:
            text = self.summary_text(self._last_trial)
            if not self._last_trial["valid"]:
                text += f" · {self._last_trial['reason']}"
            if self._last_trial.get("score") is not None:
                text += f" · 评分 {self._last_trial['score']:.1f}"
        else:
            text = "自动改写 P/I/D 与设定值，逐轮比较"
        self._elided(self.result_label, text)

    def rescore(self) -> None:
        """按当前阈值复判，并计算绝对评分；达标记录优先成为最优。"""
        for trial in self.trials:
            if trial.get("flag"):
                trial["valid"] = False
                trial["reason"] = trial["flag"]
                trial["score"] = None
                continue
            valid, reason = trial_reason(
                trial["metrics"], self.max_overshoot, self.max_steady_pct
            )
            trial["valid"] = valid
            trial["reason"] = reason
            trial["score"] = trial_score(
                trial["metrics"], self.max_overshoot, self.max_steady_pct
            )
        pool = [trial for trial in self.trials if not trial.get("flag")]
        self.best = (
            max(pool, key=lambda trial: (trial["valid"], trial["score"]))
            if pool
            else None
        )

    def set_thresholds(self, band: float, overshoot: float, steady: float) -> None:
        self.band_pct = float(band)
        self.max_overshoot = float(overshoot)
        self.max_steady_pct = float(steady)
        self.rescore()
        self._refresh_labels()

    def clear_trials(self) -> None:
        if self._auto_active:
            self._auto_stop("记录已清空 · 自动寻优停止", STATE_IDLE)
        self.trials.clear()
        self.best = None
        self._last_trial = None
        self._state = "记录已清空"
        self._kind = STATE_IDLE
        self._refresh_labels()

    # ---------- 显示 ----------
    @staticmethod
    def _elided(label: QLabel, text: str) -> None:
        label.setText(text)
        label.setToolTip(text)

    @staticmethod
    def _fmt(value: float | None, suffix: str = "", digits: int = 3) -> str:
        if value is None or not math.isfinite(float(value)):
            return "—"
        return f"{float(value):.{digits}f}{suffix}"

    @staticmethod
    def _fmt_param(value: float | None) -> str:
        """参数用有效数字显示，避免很小的增益被四舍五入成 0.000。"""
        if value is None or not math.isfinite(float(value)):
            return "—"
        return f"{float(value):.4g}"

    def summary_text(self, trial: dict) -> str:
        metrics = trial["metrics"]
        return (
            f"超调 {metrics['overshoot_pct']:.1f}% · "
            f"调节 {self._fmt(metrics['settling_s'], 's')} · "
            f"稳差 {metrics['steady_pct']:.2f}%"
        )

    def _refresh_labels(self) -> None:
        if self._auto_active:
            self._refresh_auto_labels()
            return
        if self._kind == STATE_OK:
            color = "#2E9E68"
        elif self._kind == STATE_ERROR:
            color = "#c74b5c"
        elif self._kind == STATE_ARMED:
            color = "#2d7ef1"
        else:
            color = "#7b8798"
        if self._color_kind != self._kind:
            self._color_kind = self._kind
            self.status_label.setStyleSheet(f"color: {color}; font-weight: 700;")
        self.status_label.setText(self._state)

        if self.trials:
            if self.best is not None:
                best = self.best
                score = (
                    f" · 评分 {best['score']:.1f}"
                    if best.get("score") is not None
                    else ""
                )
                head = "最优" if best["valid"] else "暂无达标 · 最接近"
                self._elided(
                    self.trial_label,
                    f"已记录 {len(self.trials)} 次 · {head} #{best['seq']}{score}",
                )
            else:
                self._elided(
                    self.trial_label,
                    f"已记录 {len(self.trials)} 次 · 暂无有效记录",
                )
        else:
            self._elided(self.trial_label, "未记录 · 点「自动寻优」开始循环")

        if self._kind == STATE_ERROR:
            text = self._state
        elif self._last_trial is not None:
            text = self.summary_text(self._last_trial)
            if not self._last_trial["valid"]:
                text += f" · {self._last_trial['reason']}"
        else:
            text = "双击卡片打开设置与记录"
        self._elided(self.result_label, text)

    def open_dialog(self) -> None:
        PidTuneDialog(self, self.window()).exec()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        child = self.childAt(event.position().toPoint())
        if isinstance(child, (QComboBox, QPushButton, QToolButton)):
            event.ignore()
            return
        self.open_dialog()
        event.accept()


class PidAutoDialog(QDialog):
    """自动寻优设置：自动改 P/I/D 与设定值，逐轮比较后收敛到最优。"""

    def __init__(self, card: PidTuningCard, parent=None):
        super().__init__(parent)
        self._card = card
        self.setWindowTitle("自动寻优设置")
        self.setMinimumWidth(460)

        spec = (card._slider_specs() or {}).get(card.slider_setpoint or "", {})
        low = float(spec.get("min", -1e6))
        high = float(spec.get("max", 1e6))
        step = abs(float(spec.get("step", 0.1))) or 0.1
        decimals = int(spec.get("decimals", 4))
        previous = card._auto_settings or {}

        lay = vbox((14, 12, 14, 14), 8)
        hint = make_label(
            "每轮自动写入一组 P/I/D，再让设定值在「从」和「到」之间循环：先回到起点静置，"
            "再阶跃到终点并记录。评分越接近 100 越好；搜索从当前参数出发，逐步试探 ±步长"
            "并在无改进时缩小步长。P/I/D 的可调范围取自对应滑块的量程。",
            "tinyMuted",
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)

        def make_spin(value: float, lo: float, hi: float, suffix: str = "", digits: int = 2):
            spin = QDoubleSpinBox()
            spin.setRange(lo, hi)
            spin.setDecimals(digits)
            spin.setSingleStep(step)
            if suffix:
                spin.setSuffix(suffix)
            spin.setValue(value)
            return spin

        span = max(high - low, 1e-9)
        base = float(previous.get("base_sp", spec.get("value", 0.0)))
        base = min(max(base, low), high)
        delta = max(abs(base) * 0.1, span * 0.05, 1e-3)
        default_target = base + delta if base + delta <= high else base - delta
        target = float(previous.get("target_sp", default_target))

        range_row = hbox(spacing=8)
        self.base_spin = make_spin(base, low, high, digits=decimals)
        range_row.addWidget(self.base_spin, 1)
        range_row.addWidget(make_label("设定值从"))
        self.target_spin = make_spin(target, low, high, digits=decimals)
        range_row.addWidget(self.target_spin, 1)
        range_row.addWidget(make_label("设定值到"))
        lay.addLayout(range_row)

        time_row = hbox(spacing=8)
        self.settle_spin = make_spin(float(previous.get("settle_s", 4.0)), 0.2, 120.0, " s")
        time_row.addWidget(self.settle_spin, 1)
        time_row.addWidget(make_label("基线静置"))
        self.observe_spin = make_spin(float(previous.get("observe_s", 4.0)), 0.5, 300.0, " s")
        time_row.addWidget(self.observe_spin, 1)
        time_row.addWidget(make_label("阶跃观察"))
        lay.addLayout(time_row)

        search_row = hbox(spacing=8)
        self.trials_spin = QSpinBox()
        self.trials_spin.setRange(2, 200)
        self.trials_spin.setValue(int(previous.get("max_trials", 18)))
        search_row.addWidget(self.trials_spin, 1)
        search_row.addWidget(make_label("最大轮数"))
        self.step_spin = make_spin(float(previous.get("step_pct", 25.0)), 1.0, 100.0, " %", 0)
        search_row.addWidget(self.step_spin, 1)
        search_row.addWidget(make_label("初始步长"))
        self.score_spin = make_spin(float(previous.get("target_score", 0.0)), 0.0, 100.0, digits=0)
        self.score_spin.setToolTip("有效且评分达到该值就提前结束；0 表示不设目标")
        search_row.addWidget(self.score_spin, 1)
        search_row.addWidget(make_label("目标评分"))
        lay.addLayout(search_row)

        self.estimate = make_label("", "pidTrial")
        self.estimate.setWordWrap(True)
        lay.addWidget(self.estimate)

        actions = hbox(spacing=8)
        actions.addStretch(1)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        start_btn = QPushButton("开始寻优")
        start_btn.setObjectName("pidAnalyze")
        start_btn.clicked.connect(self.accept)
        actions.addWidget(cancel_btn)
        actions.addWidget(start_btn)
        lay.addLayout(actions)
        self.setLayout(lay)

        for widget in (
            self.base_spin,
            self.target_spin,
            self.settle_spin,
            self.observe_spin,
            self.step_spin,
            self.score_spin,
        ):
            widget.valueChanged.connect(self._update_estimate)
        self.trials_spin.valueChanged.connect(self._update_estimate)
        self._update_estimate()

    def _update_estimate(self) -> None:
        trials = int(self.trials_spin.value())
        seconds = trials * (
            float(self.settle_spin.value()) + float(self.observe_spin.value()) + 0.3
        )
        self.estimate.setText(
            f"设定值 {self.base_spin.value():g} → {self.target_spin.value():g} 循环，"
            f"约 {trials} 轮，预计 {seconds / 60.0:.1f} 分钟（按数据时间计算，暂停会一起暂停）。"
            f"最多 {trials * 6} 个候选点，无改进时自动缩小步长。"
        )

    def accept(self) -> None:
        if abs(self.target_spin.value() - self.base_spin.value()) < 1e-9:
            QMessageBox.warning(self, "自动寻优", "目标设定值不能与基线设定值相同。")
            return
        super().accept()

    def settings(self) -> dict:
        return {
            "base_sp": float(self.base_spin.value()),
            "target_sp": float(self.target_spin.value()),
            "settle_s": float(self.settle_spin.value()),
            "observe_s": float(self.observe_spin.value()),
            "max_trials": int(self.trials_spin.value()),
            "step_pct": float(self.step_spin.value()),
            "target_score": float(self.score_spin.value()),
        }


class PidTuneDialog(QDialog):
    """试验记录：阈值、判定表、最优参数与 CSV。"""

    HEADERS = (
        "#",
        "P",
        "I",
        "D",
        "目标",
        "超调%",
        "上升ms",
        "调节s",
        "稳差%",
        "评分",
        "判定",
    )

    def __init__(self, card: PidTuningCard, parent=None):
        super().__init__(parent)
        self._card = card
        self.setWindowTitle(f"{card.title_text} · 设置与记录")
        self.setMinimumSize(820, 520)
        lay = vbox((14, 12, 14, 14), 8)

        hint = make_label(
            "阈值改完立即对已有记录重新判定；自动寻优每轮结束都会把参数与指标写进下表。"
            "评分 0~100：超调与稳态偏差按阈值归一，调节 / 上升时间按本轮窗口占比，"
            "未稳定额外加罚，越高越好。记录只保存在本次运行，可复制 CSV 留存；"
            "双击一行可复制该组参数。",
            "tinyMuted",
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)

        limits = hbox(spacing=8)
        self.band_spin = QDoubleSpinBox()
        self.band_spin.setRange(0.1, 50.0)
        self.band_spin.setDecimals(2)
        self.band_spin.setSuffix(" %")
        self.band_spin.setValue(card.band_pct)
        self.band_spin.setToolTip("稳定带：用于计算调节时间，对后续试验生效")
        limits.addWidget(self.band_spin, 1)
        limits.addWidget(make_label("稳定带"))
        self.over_spin = QDoubleSpinBox()
        self.over_spin.setRange(0.0, 500.0)
        self.over_spin.setDecimals(1)
        self.over_spin.setSuffix(" %")
        self.over_spin.setValue(card.max_overshoot)
        limits.addWidget(self.over_spin, 1)
        limits.addWidget(make_label("最大超调"))
        self.steady_spin = QDoubleSpinBox()
        self.steady_spin.setRange(0.0, 100.0)
        self.steady_spin.setDecimals(2)
        self.steady_spin.setSuffix(" %")
        self.steady_spin.setValue(card.max_steady_pct)
        limits.addWidget(self.steady_spin, 1)
        limits.addWidget(make_label("最大稳态偏差"))
        lay.addLayout(limits)

        self.best_label = make_label("当前最优：暂无记录", "pidResult")
        self.best_label.setWordWrap(True)
        lay.addWidget(self.best_label)

        self.table = QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(list(self.HEADERS))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        header = self.table.horizontalHeader()
        header.setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._refresh_detail)
        self.table.doubleClicked.connect(lambda _index: self._copy_params())
        self._style_table()
        lay.addWidget(self.table, 1)

        self.detail = make_label("选中一行查看指标；双击复制该组参数。", "pidTrial")
        self.detail.setWordWrap(True)
        lay.addWidget(self.detail)

        actions = hbox(spacing=8)
        export_btn = QPushButton("导出 CSV")
        export_btn.clicked.connect(self._export)
        copy_btn = QPushButton("复制 CSV")
        copy_btn.clicked.connect(self._copy)
        delete_btn = QPushButton("删除选中")
        delete_btn.clicked.connect(self._delete)
        clear_btn = QPushButton("清空记录")
        clear_btn.clicked.connect(self._clear)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.close)
        actions.addWidget(export_btn)
        actions.addWidget(copy_btn)
        actions.addWidget(delete_btn)
        actions.addWidget(clear_btn)
        actions.addStretch(1)
        actions.addWidget(close_btn)
        lay.addLayout(actions)
        self.setLayout(lay)

        self.band_spin.valueChanged.connect(self._apply_thresholds)
        self.over_spin.valueChanged.connect(self._apply_thresholds)
        self.steady_spin.valueChanged.connect(self._apply_thresholds)
        self.refresh()

    def _style_table(self) -> None:
        dark = self._card._dark
        header_bg = "#2A3A4D" if dark else "#F1F5F9"
        header_fg = "#E2E8F0" if dark else "#334155"
        border = "#3A4D63" if dark else "#E2E8F0"
        self.table.setStyleSheet(
            f"QTableWidget {{ border:1px solid {border}; border-radius:10px;"
            " gridline-color:rgba(120,150,190,30); font-size:12px; }"
            f"QHeaderView::section {{ background:{header_bg}; color:{header_fg};"
            " padding:6px; border:none; font-size:12px; font-weight:800; }"
        )

    def _apply_thresholds(self) -> None:
        self._card.set_thresholds(
            self.band_spin.value(), self.over_spin.value(), self.steady_spin.value()
        )
        self.refresh()

    def refresh(self) -> None:
        trials = self._card.trials
        current = self._selected_trial()
        keep_seq = current["seq"] if current is not None else None
        self.table.setRowCount(len(trials))
        best = self._card.best
        for row, trial in enumerate(trials):
            is_best = best is not None and trial is best
            values = [
                f"{'★' if is_best else ''}{trial['seq']}",
                self._card._fmt_param(trial["P"]),
                self._card._fmt_param(trial["I"]),
                self._card._fmt_param(trial["D"]),
                self._card._fmt(trial["target"]),
                f"{trial['metrics']['overshoot_pct']:.1f}",
                self._card._fmt(trial["metrics"]["rise_s"] * 1000.0, digits=0),
                self._card._fmt(trial["metrics"]["settling_s"]),
                f"{trial['metrics']['steady_pct']:.2f}",
                self._card._fmt(trial["score"], digits=1),
                trial["reason"],
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setTextAlignment(
                    Qt.AlignmentFlag.AlignLeft
                    if column in (0, 10)
                    else Qt.AlignmentFlag.AlignRight
                    | Qt.AlignmentFlag.AlignVCenter
                )
                if is_best:
                    good = bool(best and best["valid"])
                    item.setBackground(
                        QColor(31, 157, 103, 40) if good else QColor(255, 156, 61, 45)
                    )
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                elif not trial["valid"]:
                    item.setForeground(QColor("#8a94a6"))
                self.table.setItem(row, column, item)
        if keep_seq is not None:
            self._select_seq(keep_seq)
        elif best is not None:
            # 打开对话框默认选中本轮最优参数，下面详情直接显示这组 P/I/D
            self._select_seq(best["seq"])
        elif trials:
            self.table.selectRow(0)
        if best is None:
            self.best_label.setText("当前最优：暂无记录")
        else:
            score = (
                f" · 评分 {best['score']:.1f}"
                if best.get("score") is not None
                else ""
            )
            state = "达标" if best["valid"] else "未达标"
            self.best_label.setText(
                f"当前最优：第 {best['seq']} 次 · "
                f"P {self._card._fmt_param(best['P'])} "
                f"I {self._card._fmt_param(best['I'])} "
                f"D {self._card._fmt_param(best['D'])} · {state}{score}"
            )
        self._refresh_detail()

    def _selected_trial(self) -> dict | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._card.trials):
            return self._card.trials[row]
        return None

    def _select_seq(self, seq: int) -> None:
        for row, trial in enumerate(self._card.trials):
            if trial["seq"] == seq:
                self.table.selectRow(row)
                self.table.scrollTo(self.table.model().index(row, 0))
                return

    def _refresh_detail(self) -> None:
        trial = self._selected_trial()
        if trial is None:
            self.detail.setText("选中一行查看指标；双击有效记录可标记为「采用」。")
            return
        metrics = trial["metrics"]
        params = " ".join(
            f"{key} {self._card._fmt_param(trial[key])}" for key in ("P", "I", "D")
            if trial[key] is not None
        ) or "参数未绑定"
        span = f"{trial['start_ms'] / 1000:.2f}s → {trial['end_ms'] / 1000:.2f}s"
        text = (
            f"第 {trial['seq']} 次 · {params} · 目标 {metrics['goal']:.4f}（{trial['source']}）\n"
            f"区间 {span} · 初值 {metrics['initial']:.4f} · 峰值偏差 {metrics['overshoot_pct']:.1f}% "
            f"· 上升 {self._card._fmt(metrics['rise_s'] * 1000.0, 'ms', 0)} "
            f"· 调节 {self._card._fmt(metrics['settling_s'], 's')} "
            f"· 稳差 {metrics['steady_pct']:.2f}% · IAE {metrics['iae_pct']:.1f}%·s\n"
            f"判定：{trial['reason']}"
        )
        if trial.get("score") is not None:
            text += f" · 评分 {trial['score']:.1f}"
        self.detail.setText(text)

    def _copy_params(self) -> None:
        trial = self._selected_trial()
        if trial is None:
            return
        parts = [f"{key}={self._card._fmt_param(trial[key])}" for key in ("P", "I", "D")]
        QApplication.clipboard().setText(" ".join(parts))
        self.detail.setText(
            f"已复制第 {trial['seq']} 次参数：{'  '.join(parts)}（可直接粘贴回命令面板）"
        )

    def _delete(self) -> None:
        row = self.table.currentRow()
        trials = self._card.trials
        if not (0 <= row < len(trials)):
            return
        target = trials.pop(row)
        for index, trial in enumerate(trials, start=1):
            trial["seq"] = index
        if self._card._last_trial is target:
            self._card._last_trial = None
        self._card.rescore()
        self._card._refresh_labels()
        self.refresh()

    def _clear(self) -> None:
        if not self._card.trials:
            return
        answer = QMessageBox.question(
            self,
            "清空记录",
            "确定清空全部试验记录？该操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._card.clear_trials()
        self.refresh()

    def _csv_text(self) -> str:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(
            [
                "序号",
                "P",
                "I",
                "D",
                "目标",
                "超调%",
                "上升ms",
                "调节s",
                "稳差%",
                "评分",
                "判定",
                "来源",
                "最优",
                "开始ms",
                "结束ms",
            ]
        )
        best = self._card.best
        for trial in self._card.trials:
            metrics = trial["metrics"]
            writer.writerow(
                [
                    trial["seq"],
                    self._fmt_cell(trial["P"]),
                    self._fmt_cell(trial["I"]),
                    self._fmt_cell(trial["D"]),
                    f"{trial['target']:.6g}",
                    f"{metrics['overshoot_pct']:.2f}",
                    self._fmt_cell(metrics["rise_s"] * 1000.0, 1),
                    self._fmt_cell(metrics["settling_s"], 4),
                    f"{metrics['steady_pct']:.3f}",
                    self._fmt_cell(trial["score"], 1),
                    trial["reason"],
                    trial.get("source", ""),
                    "★" if trial is best else "",
                    f"{trial['start_ms']:.1f}",
                    f"{trial['end_ms']:.1f}",
                ]
            )
        return buffer.getvalue()

    def _copy(self) -> None:
        if not self._card.trials:
            self.detail.setText("暂无可复制的记录。")
            return
        QApplication.clipboard().setText(self._csv_text())
        self.detail.setText(
            f"已复制 {len(self._card.trials)} 条记录到剪贴板（CSV，可直接粘贴到表格）。"
        )

    def _export(self) -> None:
        if not self._card.trials:
            self.detail.setText("暂无可导出的记录。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出调参记录",
            f"pid_records_{time.strftime('%Y%m%d_%H%M%S')}.csv",
            "CSV 文件 (*.csv);;所有文件 (*.*)",
        )
        if not path:
            return
        if not path.lower().endswith(".csv"):
            path += ".csv"
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as handle:
                handle.write(self._csv_text())
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        self.detail.setText(f"已导出 {len(self._card.trials)} 条记录：{path}")

    @staticmethod
    def _fmt_cell(value, digits: int = 4) -> str:
        if value is None:
            return ""
        try:
            number = float(value)
        except (TypeError, ValueError):
            return ""
        if not math.isfinite(number):
            return ""
        return f"{number:.{digits}g}"

    def closeEvent(self, event) -> None:  # noqa: N802
        self._card._refresh_labels()
        super().closeEvent(event)
