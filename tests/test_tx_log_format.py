"""Abc / Hex / JustFloat 切换同时作用于 TX 日志。"""

import struct
from unittest.mock import patch

import pytest

from vofa.protocol import JUSTFLOAT_TAIL


@pytest.fixture
def window(qapp):
    from vofa.main_window import MainWindow

    win = MainWindow()
    yield win
    win.timer.stop()
    win.port_timer.stop()
    win.close()


CMD = bytes.fromhex("01 03 00 00 00 01 84 0A")
CMD_HEX = "01 03 00 00 00 01 84 0A"


def test_tx_payload_follows_display_mode(window):
    window.set_rx_display_mode("hex", announce=False)
    assert window._format_tx_payload(CMD) == CMD_HEX

    window.set_rx_display_mode("abc", announce=False)
    assert window._format_tx_payload(b"HI\n") == "HI ⏎ "

    window.set_rx_display_mode("justfloat", announce=False)
    frame = struct.pack("<2f", 1.5, -2.0) + JUSTFLOAT_TAIL
    text = window._format_tx_payload(frame)
    assert "I0=+1.500" in text
    assert "I1=-2.000" in text
    # 普通命令帧不是 JustFloat，回退 Hex 而不是误解析成浮点
    assert window._format_tx_payload(CMD) == CMD_HEX


def test_send_payload_uses_current_log_mode(window):
    window.set_rx_display_mode("abc", announce=False)

    with patch.object(window, "log_rx") as log:
        window.send_payload(b"OK\r\n")

    log.assert_called_once_with("[tx] OK ⏎ ", kind="tx")
