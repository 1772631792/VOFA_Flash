"""PID 调参：自动改 P/I/D 与设定值，判定响应质量，记录并比较找最优参数。"""

from __future__ import annotations

import csv
import io
import math
import random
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


from ..pid_analysis import (
    evaluate_trial,
    find_step_index,
    random_restart_params,
    trial_reason,
    trial_score,
)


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
        self._auto_safe_bounds: dict[str, tuple[float, float]] = {}
        self._auto_restarts_left = 0
        self._auto_restart_count = 0
        self._auto_rng = random.Random()
        self._auto_count = 0
        self._auto_settings: dict | None = None
        self._auto_last_now: float | None = None
        self._auto_progress_at = 0.0
        self._auto_hold = False
        self._auto_holding = False
        self._auto_pause_remaining = 0.0
        self._auto_pause_reason = ""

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

        auto_actions = hbox(spacing=6)
        self.auto_btn = QPushButton("自动寻优")
        self.auto_btn.setObjectName("pidAuto")
        self.auto_btn.setToolTip(
            "自动写入 P/I/D 与设定值，逐轮比较后找出最优参数；双击卡片可改阈值、看记录"
        )
        self.auto_btn.setFixedHeight(28)
        self.auto_btn.clicked.connect(self.toggle_auto)
        auto_actions.addWidget(self.auto_btn, 2)
        self.auto_pause_btn = QPushButton("暂停寻优")
        self.auto_pause_btn.setToolTip("冻结当前轮次的剩余时间；继续后从原阶段接着跑")
        self.auto_pause_btn.setFixedHeight(28)
        self.auto_pause_btn.setEnabled(False)
        self.auto_pause_btn.clicked.connect(self.toggle_auto_hold)
        auto_actions.addWidget(self.auto_pause_btn, 1)
        lay.addLayout(auto_actions)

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
        """逐帧数值由 update_series 提供；保留接口以兼容控件面板。"""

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
        """读取滑块量程并写入参数；由控件面板注入。"""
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

    def toggle_auto_hold(self) -> None:
        """手动冻结/恢复当前轮次；与全局波形暂停互不覆盖。"""
        if not self._auto_active:
            return
        if self._auto_hold:
            self._auto_hold = False
            if not self._paused:
                self._resume_auto()
        else:
            self._auto_hold = True
            self._hold_auto("手动暂停")
        self._set_auto_style(True)
        self._refresh_labels()

    def _hold_auto(self, reason: str) -> None:
        if self._auto_holding:
            return
        self._auto_pause_remaining = max(
            0.0, self._auto_deadline - float(self._now or 0.0)
        )
        self._auto_holding = True
        self._auto_pause_reason = reason

    def _resume_auto(self) -> None:
        if not self._auto_holding:
            return
        self._auto_deadline = float(self._now or 0.0) + self._auto_pause_remaining
        self._auto_holding = False
        self._auto_pause_reason = ""
        self._auto_pause_remaining = 0.0
        self._auto_progress_at = time.monotonic()

    def _start_auto(self, settings: dict) -> None:
        specs = self._slider_specs()
        setpoint_spec = specs.get(self.slider_setpoint or "", {})
        sp_low = float(setpoint_spec.get("min", -1e9))
        sp_high = float(setpoint_spec.get("max", 1e9))
        for key in ("base_sp", "target_sp"):
            value = float(settings.get(key, 0.0))
            if not sp_low <= value <= sp_high:
                self._fail(f"{key} 超出目标滑块量程")
                return

        base_params: dict[str, float] = {}
        self._auto_steps = {}
        self._auto_safe_bounds = {}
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
            safe_low = float(settings.get(f"safe_{axis}_min", low))
            safe_high = float(settings.get(f"safe_{axis}_max", high))
            safe_low = min(max(safe_low, low), high)
            safe_high = min(max(safe_high, low), high)
            if safe_low > safe_high:
                self._fail(f"{axis} 安全范围无效")
                return
            self._auto_safe_bounds[axis] = (safe_low, safe_high)
            value = min(max(value, safe_low), safe_high)
            base_params[axis] = value
            span = max(safe_high - safe_low, 1e-9)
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
        self._auto_restarts_left = max(0, int(settings.get("restarts", 0)))
        self._auto_restart_count = 0
        self._auto_rng = random.Random()
        self._auto_hold = False
        self._auto_holding = False
        self._auto_pause_remaining = 0.0
        self._auto_pause_reason = ""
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
        elif (
            not self._paused
            and not self._auto_hold
            and time.monotonic() - self._auto_progress_at > 5.0
        ):
            self._auto_stop("数据中断 · 自动寻优停止", STATE_ERROR)
            return
        if self._paused or self._auto_hold:
            reason = "波形暂停" if self._paused else "手动暂停"
            if self._paused and self._auto_hold:
                reason = "波形暂停 · 手动暂停"
            self._hold_auto(reason)
            self._refresh_labels()
            return
        if self._auto_holding:
            self._resume_auto()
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
            candidate = self._restart_candidate()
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
        low, high = self._auto_safe_bounds.get(axis, (-1e9, 1e9))
        spec = self._slider_specs().get(title or "", {})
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

    def _restart_candidate(self) -> dict | None:
        if self._auto_restarts_left <= 0 or not self._auto_safe_bounds:
            return None
        specs = self._slider_specs()
        decimals = {
            axis: int(
                specs.get(title or "", {}).get("decimals", 4)
            )
            for axis, title in (
                ("P", self.slider_p),
                ("I", self.slider_i),
                ("D", self.slider_d),
            )
        }
        candidate = random_restart_params(
            self._auto_best_params,
            self._auto_safe_bounds,
            self._auto_steps,
            decimals,
            self._auto_tested,
            self._auto_rng,
        )
        if candidate is None:
            return None
        self._auto_restarts_left -= 1
        self._auto_restart_count += 1
        self._auto_scale = 1.0
        self._auto_tested.add(self._param_key(candidate))
        return candidate

    def _auto_stop(self, message: str, kind: str) -> None:
        was_best = self._auto_best_params if kind == STATE_OK else {}
        self._auto_active = False
        self._auto_phase = ""
        self._auto_start_ms = None
        self._auto_last_now = None
        self._start_params = {}
        self._auto_count = 0
        self._auto_hold = False
        self._auto_holding = False
        self._auto_pause_remaining = 0.0
        self._auto_pause_reason = ""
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
        self.auto_pause_btn.setEnabled(running)
        self.auto_pause_btn.setText(
            "继续寻优" if running and self._auto_hold else "暂停寻优"
        )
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
        restarts = int(settings.get("restarts", 0))
        if restarts:
            head += f" · 重启 {self._auto_restart_count}/{restarts}"
        paused = self._paused or self._auto_hold or self._auto_holding
        remaining_ms = (
            self._auto_pause_remaining
            if paused
            else self._auto_deadline - (self._now or 0.0)
        )
        left = max(0.0, remaining_ms) / 1000.0
        if paused:
            reason = self._auto_pause_reason or (
                "波形暂停" if self._paused else "手动暂停"
            )
            self._state = f"{head} · 已暂停（{reason}）· 剩余 {left:.1f}s"
            self._kind = STATE_ERROR
        elif self._auto_phase == "settle":
            self._state = f"{head} · 基线静置 {left:.1f}s"
            self._kind = STATE_ARMED
        elif self._auto_phase == "step":
            self._state = f"{head} · 阶跃观察 {left:.1f}s"
            self._kind = STATE_ARMED
        color = "#2d7ef1" if not paused else "#c74b5c"
        if self._color_kind != ("auto", paused):
            self._color_kind = ("auto", paused)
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

        specs = card._slider_specs() or {}
        spec = specs.get(card.slider_setpoint or "", {})
        low = float(spec.get("min", -1e6))
        high = float(spec.get("max", 1e6))
        step = abs(float(spec.get("step", 0.1))) or 0.1
        decimals = int(spec.get("decimals", 4))
        previous = card._auto_settings or {}

        lay = vbox((14, 12, 14, 14), 8)
        hint = make_label(
            "每轮自动写入一组 P/I/D，再让设定值在「从」和「到」之间循环：先回到起点静置，"
            "再阶跃到终点并记录。评分越接近 100 越好；搜索从当前参数出发，逐步试探 ±步长，"
            "收敛后可随机换起点继续。P/I/D 只会写入下方安全范围内的值，点「开始寻优」后直接执行。",
            "tinyMuted",
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)

        def make_spin(
            value: float,
            lo: float,
            hi: float,
            suffix: str = "",
            digits: int = 2,
            single_step: float | None = None,
        ):
            spin = QDoubleSpinBox()
            spin.setRange(lo, hi)
            spin.setDecimals(digits)
            spin.setSingleStep(step if single_step is None else single_step)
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

        lay.addWidget(make_label("P/I/D 安全范围 · 自动寻优不会写入范围外的值", "tinyMuted"))
        self.safe_spins: dict[str, tuple[QDoubleSpinBox, QDoubleSpinBox]] = {}
        for axis, title in (
            ("P", card.slider_p),
            ("I", card.slider_i),
            ("D", card.slider_d),
        ):
            axis_spec = specs.get(title or "", {})
            axis_low = float(axis_spec.get("min", -1e6))
            axis_high = float(axis_spec.get("max", 1e6))
            axis_decimals = int(axis_spec.get("decimals", 4))
            axis_step = abs(float(axis_spec.get("step", 0.0))) or 1e-4
            safe_row = hbox(spacing=8)
            min_spin = make_spin(
                float(previous.get(f"safe_{axis}_min", axis_low)),
                axis_low,
                axis_high,
                digits=axis_decimals,
                single_step=axis_step,
            )
            safe_row.addWidget(min_spin, 1)
            safe_row.addWidget(make_label(f"{axis} 下限"))
            max_spin = make_spin(
                float(previous.get(f"safe_{axis}_max", axis_high)),
                axis_low,
                axis_high,
                digits=axis_decimals,
                single_step=axis_step,
            )
            safe_row.addWidget(max_spin, 1)
            safe_row.addWidget(make_label("上限"))
            self.safe_spins[axis] = (min_spin, max_spin)
            lay.addLayout(safe_row)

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

        restart_row = hbox(spacing=8)
        self.restart_spin = QSpinBox()
        self.restart_spin.setRange(0, 8)
        self.restart_spin.setValue(int(previous.get("restarts", 2)))
        self.restart_spin.setToolTip("局部收敛后在安全范围内随机换起点，0 表示不换")
        restart_row.addWidget(self.restart_spin, 1)
        restart_row.addWidget(make_label("随机重启次数（收敛后换起点）"))
        lay.addLayout(restart_row)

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
        self.restart_spin.valueChanged.connect(self._update_estimate)
        for min_spin, max_spin in self.safe_spins.values():
            min_spin.valueChanged.connect(self._update_estimate)
            max_spin.valueChanged.connect(self._update_estimate)
        self._update_estimate()

    def _update_estimate(self) -> None:
        trials = int(self.trials_spin.value())
        restarts = int(self.restart_spin.value())
        seconds = trials * (
            float(self.settle_spin.value()) + float(self.observe_spin.value()) + 0.3
        )
        safe_text = "、".join(
            f"{axis} {low.value():g}~{high.value():g}"
            for axis, (low, high) in self.safe_spins.items()
        )
        self.estimate.setText(
            f"设定值 {self.base_spin.value():g} → {self.target_spin.value():g} 循环，"
            f"约 {trials} 轮、最多 {restarts} 次随机重启，预计 {seconds / 60.0:.1f} 分钟。"
            f"安全范围：{safe_text}。暂停会冻结当前轮次剩余时间。"
        )

    def accept(self) -> None:
        if abs(self.target_spin.value() - self.base_spin.value()) < 1e-9:
            QMessageBox.warning(self, "自动寻优", "目标设定值不能与基线设定值相同。")
            return
        for axis, (low, high) in self.safe_spins.items():
            if low.value() >= high.value():
                QMessageBox.warning(self, "自动寻优", f"{axis} 的安全下限必须小于上限。")
                return
        super().accept()

    def settings(self) -> dict:
        settings = {
            "base_sp": float(self.base_spin.value()),
            "target_sp": float(self.target_spin.value()),
            "settle_s": float(self.settle_spin.value()),
            "observe_s": float(self.observe_spin.value()),
            "max_trials": int(self.trials_spin.value()),
            "step_pct": float(self.step_spin.value()),
            "target_score": float(self.score_spin.value()),
            "restarts": int(self.restart_spin.value()),
        }
        for axis, (low, high) in self.safe_spins.items():
            settings[f"safe_{axis}_min"] = float(low.value())
            settings[f"safe_{axis}_max"] = float(high.value())
        return settings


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
