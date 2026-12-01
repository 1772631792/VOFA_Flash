"""PID 试验的纯分析逻辑：阶跃检测、响应指标、判定与评分。

只依赖 numpy / math，不依赖 Qt，便于单元测试和后续替换搜索策略。
"""

from __future__ import annotations

import math
import random
from collections.abc import Collection, Mapping

import numpy as np

PID_AXES = ("P", "I", "D")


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


def param_key(params: Mapping[str, float]) -> tuple[float, ...]:
    """候选参数去重键，UI 的搜索记录和分析层共用同一精度。"""
    return tuple(round(float(params[axis]), 9) for axis in PID_AXES)


def random_restart_params(
    best: Mapping[str, float],
    bounds: Mapping[str, tuple[float, float]],
    steps: Mapping[str, float],
    decimals: Mapping[str, int],
    tested: Collection[tuple[float, ...]],
    rng: random.Random,
    attempts: int = 40,
) -> dict[str, float] | None:
    """收敛后换起点：一半围绕最优点扰动，一半在安全范围内均匀采样。

    返回 None 表示安全范围内已经找不到没试过的候选点。
    """
    seen = set(tested)
    for attempt in range(max(1, attempts)):
        candidate: dict[str, float] = {}
        for axis in PID_AXES:
            low, high = (float(value) for value in bounds[axis])
            span = max(high - low, 0.0)
            step = abs(float(steps.get(axis, 0.0)))
            if attempt % 2 == 0:
                sigma = max(step * 2.0, span * 0.15, 1e-9)
                value = float(best[axis]) + rng.gauss(0.0, sigma)
            else:
                value = rng.uniform(low, high) if span > 0 else low
            value = min(max(value, low), high)
            digits = max(0, min(int(decimals.get(axis, 4)), 6))
            candidate[axis] = round(value, digits)
        key = param_key(candidate)
        if key not in seen:
            seen.add(key)
            return candidate
    return None
