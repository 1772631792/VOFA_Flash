import pytest

from vofa.mixins.simulation import SimulationMixin


class _Sim(SimulationMixin):
    pass


def _response(kp: float, ki: float, kd: float, seconds: float = 4.0):
    sim = _Sim()
    sim._pid_states = [_Sim._new_pid_state(0)]
    sim._pid_gains = (kp, ki, kd)
    sim._pid_target = 1.0
    dt = 0.001
    values = [sim._pid_step(dt, 0) for _ in range(int(seconds / dt))]
    return values


def test_pid_closed_loop_settles_within_observation_window():
    values = _response(2.5, 0.3, 0.25)
    assert values[-1] == pytest.approx(1.0, abs=0.02)
    assert max(values) < 1.25


def test_derivative_gain_reduces_overshoot():
    low_d = _response(2.5, 0.3, 0.05)
    high_d = _response(2.5, 0.3, 0.5)
    assert max(low_d) - 1.0 > 0.3
    assert max(high_d) - 1.0 < 0.05


def test_missing_integral_leaves_steady_error():
    values = _response(2.5, 0.0, 0.25)
    assert abs(values[-1] - 1.0) > 0.01
