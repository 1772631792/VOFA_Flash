"""模拟 PID 响应时自动加入并绑定 PID 调参卡片。"""

from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

from vofa.constants import PID_SETPOINT_CHANNEL, UI_TICK_MS
from vofa.ui.pid_tune import PidAutoDialog, PidTuningCard


@pytest.fixture
def window(qapp):
    from vofa.main_window import MainWindow

    with patch("vofa.mixins.simulation.save_setting"):
        win = MainWindow()
        yield win
    win.timer.stop()
    win.port_timer.stop()
    win.close()


def _pid_cards(window):
    return [c for c in window.display_panel.cards if isinstance(c, PidTuningCard)]


def test_pid_mode_auto_adds_bound_card(window):
    assert not _pid_cards(window)

    window.apply_sim_mode(2)  # PID 响应

    cards = _pid_cards(window)
    assert len(cards) == 1
    card = cards[0]
    assert getattr(card, "_auto_pid_mode_card", False) is True
    assert card.measure_channel == 0
    assert card.return_setpoint_channel == PID_SETPOINT_CHANNEL
    assert (card.slider_setpoint, card.slider_p, card.slider_i, card.slider_d) == (
        "目标",
        "P",
        "I",
        "D",
    )
    assert card.measure_combo.currentData() == 0
    assert card.return_setpoint_combo.currentData() == PID_SETPOINT_CHANNEL
    assert card.slider_setpoint_combo.currentData() == "目标"

    window.generate_demo_data()
    assert window.channel_count == 2  # I0 响应 + 一路设定回传
    assert window.channel_names[PID_SETPOINT_CHANNEL] == "设定"
    assert window.last_values[PID_SETPOINT_CHANNEL] == pytest.approx(0.0)

    specs = window._pid_slider_specs()
    assert specs["目标"]["min"] == pytest.approx(0.0)
    assert specs["目标"]["max"] == pytest.approx(2.0)
    assert specs["目标"]["value"] == pytest.approx(0.0)

    dialog = PidAutoDialog(card, window)
    assert dialog.base_spin.value() == pytest.approx(0.0)
    assert dialog.target_spin.value() == pytest.approx(2.0)


def test_leaving_pid_mode_removes_auto_card_and_reenter_is_unique(window):
    window.apply_sim_mode(2)
    assert len(_pid_cards(window)) == 1

    window.apply_sim_mode(1)  # 阶跃响应
    assert not _pid_cards(window)

    window.apply_sim_mode(2)
    assert len(_pid_cards(window)) == 1


def test_auto_dialog_starts_without_confirmation(window):
    window.apply_sim_mode(2)
    dialog = PidAutoDialog(_pid_cards(window)[0], window)

    with patch.object(
        QMessageBox, "question", side_effect=AssertionError("不应弹出二次确认")
    ):
        dialog.accept()

    assert dialog.result() == QDialog.DialogCode.Accepted


def test_manual_pid_card_binds_when_added_in_sim_mode(window):
    window.display_panel.add_pid_tuning()

    card = _pid_cards(window)[0]
    assert card.measure_channel == 0
    assert card.return_setpoint_channel == 0
    assert card.measure_combo.currentData() == 0
    assert card.return_setpoint_combo.currentData() == 0


def test_manual_pid_card_is_reused_in_pid_mode(window):
    window.display_panel.add_pid_tuning()

    window.apply_sim_mode(2)

    cards = _pid_cards(window)
    assert len(cards) == 1
    assert cards[0].slider_setpoint == "目标"
    assert cards[0].measure_channel == 0
    assert cards[0].return_setpoint_channel == PID_SETPOINT_CHANNEL


def test_entering_sim_mode_binds_existing_pid_card(window):
    window.on_iface_changed("串口")
    window.display_panel.add_pid_tuning()
    card = _pid_cards(window)[0]
    assert card.measure_channel is None

    window.on_iface_changed("模拟模式")

    assert card.measure_channel == 0
    assert card.return_setpoint_channel == 0


def test_demo_samples_follow_ui_tick(window):
    before = window.sample_index
    window.generate_demo_data()
    added = window.sample_index - before

    # 默认采样率 1000Hz，按 16ms 刷新节拍每批约 16 个点
    assert abs(added - 1000 * UI_TICK_MS / 1000.0) <= 1
