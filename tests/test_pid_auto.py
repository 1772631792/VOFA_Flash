"""自动寻优策略测试：安全范围、暂停恢复与随机重启。"""

import random

import pytest

from vofa.pid_analysis import random_restart_params
from vofa.ui.pid_tune import PidAutoDialog, PidTuningCard


def _spec(value: float, low: float, high: float) -> dict:
    return {
        "value": value,
        "min": low,
        "max": high,
        "step": 0.01,
        "decimals": 3,
    }


def test_random_restart_stays_in_safe_bounds_and_skips_tested():
    bounds = {
        "P": (0.1, 2.0),
        "I": (0.0, 1.0),
        "D": (-1.0, 1.0),
    }
    steps = {"P": 0.2, "I": 0.1, "D": 0.1}
    tested = {(1.0, 0.5, 0.0)}
    rng = random.Random(7)
    candidate = random_restart_params(
        {"P": 1.0, "I": 0.5, "D": 0.0},
        bounds,
        steps,
        {"P": 3, "I": 3, "D": 3},
        tested,
        rng,
    )
    assert candidate is not None
    for axis, (low, high) in bounds.items():
        assert low <= candidate[axis] <= high
    assert tuple(candidate[axis] for axis in ("P", "I", "D")) not in tested


def test_random_restart_exhausted_returns_none():
    candidate = random_restart_params(
        {"P": 1.0, "I": 0.5, "D": 0.0},
        {"P": (1.0, 1.0), "I": (0.5, 0.5), "D": (0.0, 0.0)},
        {"P": 0.0, "I": 0.0, "D": 0.0},
        {"P": 3, "I": 3, "D": 3},
        {(1.0, 0.5, 0.0)},
        random.Random(1),
    )
    assert candidate is None


def test_start_auto_clamps_params_to_safe_range(qapp):
    card = PidTuningCard()
    specs = {
        "sp": _spec(0.0, -10.0, 10.0),
        "P": _spec(5.0, 0.0, 10.0),
        "I": _spec(0.4, 0.0, 2.0),
        "D": _spec(0.2, 0.0, 2.0),
    }
    written: list[tuple[str, float]] = []
    card.slider_setpoint = "sp"
    card.slider_p = "P"
    card.slider_i = "I"
    card.slider_d = "D"
    card.measure_channel = 0
    card._now = 1000.0
    card.set_slider_io(lambda: specs, lambda title, value: written.append((title, value)) or True)

    card._start_auto(
        {
            "base_sp": 0.0,
            "target_sp": 1.0,
            "settle_s": 2.0,
            "observe_s": 3.0,
            "max_trials": 6,
            "step_pct": 20.0,
            "target_score": 0.0,
            "restarts": 2,
            "safe_P_min": 0.1,
            "safe_P_max": 1.0,
            "safe_I_min": 0.0,
            "safe_I_max": 1.0,
            "safe_D_min": 0.0,
            "safe_D_max": 1.0,
        }
    )

    assert card._auto_safe_bounds["P"] == pytest.approx((0.1, 1.0))
    assert dict(written)["P"] == pytest.approx(1.0)
    assert dict(written)["sp"] == pytest.approx(0.0)
    assert card._auto_restarts_left == 2


def test_manual_hold_freezes_and_resumes_deadline(qapp):
    card = PidTuningCard()
    card._auto_active = True
    card._auto_phase = "step"
    card._auto_settings = {"max_trials": 4, "restarts": 1}
    card._now = 1000.0
    card._auto_deadline = 3000.0

    card.toggle_auto_hold()
    assert card._auto_hold is True
    assert card._auto_pause_remaining == pytest.approx(2000.0)
    assert card.auto_pause_btn.text() == "继续寻优"

    card._now = 6000.0
    card._auto_tick()
    assert card._auto_deadline == pytest.approx(3000.0)
    assert card._auto_phase == "step"
    assert "剩余 2.0s" in card.status_label.text()

    card.toggle_auto_hold()
    assert card._auto_hold is False
    assert card._auto_deadline == pytest.approx(8000.0)
    assert card.auto_pause_btn.text() == "暂停寻优"


def test_global_pause_also_freezes_deadline(qapp):
    card = PidTuningCard()
    card._auto_active = True
    card._auto_phase = "settle"
    card._auto_settings = {"max_trials": 4}
    card._now = 500.0
    card._auto_deadline = 2500.0

    card.update_series({"now": 500.0, "paused": True, "sliders": {}, "names": []})
    assert card._auto_holding is True
    assert card._auto_pause_remaining == pytest.approx(2000.0)

    card.update_series({"now": 4000.0, "paused": False, "sliders": {}, "names": []})
    assert card._auto_holding is False
    assert card._auto_deadline == pytest.approx(6000.0)


def test_dialog_exposes_safety_and_restart_settings(qapp):
    card = PidTuningCard()
    specs = {
        "sp": _spec(0.0, -10.0, 10.0),
        "P": _spec(0.5, 0.0, 10.0),
        "I": _spec(0.4, 0.0, 2.0),
        "D": _spec(0.2, 0.0, 2.0),
    }
    card.slider_setpoint = "sp"
    card.slider_p = "P"
    card.slider_i = "I"
    card.slider_d = "D"
    card.set_slider_io(lambda: specs, lambda _title, _value: True)

    dialog = PidAutoDialog(card)
    dialog.safe_spins["P"][0].setValue(0.2)
    dialog.safe_spins["P"][1].setValue(1.1)
    dialog.restart_spin.setValue(3)
    settings = dialog.settings()

    assert settings["safe_P_min"] == pytest.approx(0.2)
    assert settings["safe_P_max"] == pytest.approx(1.1)
    assert settings["restarts"] == 3
