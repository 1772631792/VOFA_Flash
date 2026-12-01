"""放大/跟随时的 X 范围更新降载测试。"""

from unittest.mock import patch

from vofa.plot_widget import X_RANGE_TOL, PlotPage


def test_set_x_range_skips_tiny_change(qapp):
    page = PlotPage()
    with patch.object(page, "setXRange", wraps=page.setXRange) as setter:
        page._set_x_range(1000.0, 2000.0)
        assert setter.call_count == 1

        delta = 1000.0 * X_RANGE_TOL * 0.5
        page._set_x_range(1000.0 + delta, 2000.0 + delta)
        assert setter.call_count == 1

        page._set_x_range(2000.0, 3000.0)
        assert setter.call_count == 2
    page.close()
