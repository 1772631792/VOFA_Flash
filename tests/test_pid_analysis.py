import math

import numpy as np
import pytest

from vofa.pid_analysis import (
    evaluate_trial,
    find_step_index,
    trial_reason,
    trial_score,
)


@pytest.mark.parametrize("step", [37, 300, 501, 1234])
def test_find_step_index_exact(step):
    values = np.zeros(2000)
    values[step:] = 5.0
    index, baseline, goal = find_step_index(values)
    assert index == step
    assert baseline == pytest.approx(0.0, abs=1e-6)
    assert goal == pytest.approx(5.0, abs=1e-6)


def test_find_step_index_noisy_setpoint():
    rng = np.random.default_rng(7)
    values = np.ones(1200) * 2.0
    values[640:] = 4.0
    values += rng.normal(0.0, 0.01, values.size)
    index, baseline, goal = find_step_index(values)
    assert abs(index - 640) <= 2
    assert baseline == pytest.approx(2.0, abs=0.05)
    assert goal == pytest.approx(4.0, abs=0.05)


def test_find_step_index_flat_raises():
    with pytest.raises(ValueError, match="没有设定值变化"):
        find_step_index(np.ones(500) * 3.0)


def test_find_step_index_ramp_fallback():
    values = np.linspace(0.0, 5.0, 1000)
    index, baseline, goal = find_step_index(values)
    # 斜坡没有平台，回退路径用首尾窗中位数估计起点/终点
    assert 1 <= index <= 200
    assert baseline < 0.2
    assert goal > 4.5


def _step_response(overshoot: float = 0.12, noise: float = 0.002):
    t = np.arange(4001, dtype=float)  # ms
    sp = np.zeros_like(t)
    sp[1000:] = 1.0
    x = (t - 1000.0) / 1000.0
    x = np.maximum(x, 0.0)
    fb = 1.0 - np.exp(-6.0 * x) * (
        np.cos(9.0 * x) + 0.55 * np.sin(9.0 * x)
    )
    fb *= 1.0 + overshoot * np.exp(-3.0 * x)
    rng = np.random.default_rng(11)
    return t, sp, fb + rng.normal(0.0, noise, t.size)


def test_evaluate_trial_with_setpoint_channel():
    t, sp, fb = _step_response()
    metrics = evaluate_trial(t, sp, fb)
    assert metrics["goal"] == pytest.approx(1.0, abs=1e-6)
    assert metrics["initial"] == pytest.approx(0.0, abs=0.01)
    assert bool(metrics["stable"]) is True
    assert 0.0 <= metrics["overshoot_pct"] < 30.0
    assert metrics["steady_pct"] < 2.0
    assert math.isfinite(metrics["rise_s"])
    assert metrics["settling_s"] < 2.0


def test_evaluate_trial_auto_uses_known_initial():
    t, _sp, fb = _step_response()
    metrics = evaluate_trial(t, None, fb, target=1.0, initial_value=0.0)
    assert metrics["goal"] == pytest.approx(1.0)
    assert metrics["initial"] == pytest.approx(0.0)
    assert bool(metrics["stable"]) is True


def test_evaluate_trial_rejects_bad_inputs():
    t, sp, fb = _step_response()
    with pytest.raises(ValueError, match="长度不一致"):
        evaluate_trial(t, sp, fb[:-1])
    with pytest.raises(ValueError, match="递增"):
        evaluate_trial(t[::-1], sp[::-1], fb[::-1])
    with pytest.raises(ValueError, match="未绑定设定值"):
        evaluate_trial(t, None, fb)


def test_trial_reason_respects_thresholds():
    metrics = {"stable": True, "overshoot_pct": 10.0, "steady_pct": 1.0}
    assert trial_reason(metrics, 20.0, 2.0) == (True, "有效")
    assert trial_reason(metrics, 5.0, 2.0) == (False, "超调超限")
    assert trial_reason(metrics, 20.0, 0.5) == (False, "稳态偏差超限")
    assert trial_reason({**metrics, "stable": False}, 20.0, 2.0) == (False, "未稳定")


def test_trial_score_range_and_monotonic():
    good = {"stable": True, "overshoot_pct": 3.0, "steady_pct": 0.3,
            "settling_s": 0.4, "rise_s": 0.1, "duration_s": 4.0}
    bad = {**good, "stable": False, "overshoot_pct": 25.0, "steady_pct": 5.0,
           "settling_s": 3.9}
    good_score = trial_score(good, 20.0, 2.0)
    bad_score = trial_score(bad, 20.0, 2.0)
    assert 0.0 <= bad_score < good_score <= 100.0
