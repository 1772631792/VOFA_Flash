"""放大/跟随时的 X 范围更新降载测试。"""

from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, QSettings, Qt

from vofa.plot_widget import DISPLAY_POINTS, X_RANGE_TOL, PlotPage


class _WheelEvent:
    def __init__(self, modifiers=Qt.NoModifier):
        self._modifiers = modifiers
        self.accepted = False

    def angleDelta(self):
        return QPoint(0, 120)

    def position(self):
        return QPointF(100.0, 100.0)

    def modifiers(self):
        return self._modifiers

    def accept(self):
        self.accepted = True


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

    vb = page.getPlotItem().getViewBox()
    vb.setXRange(0.0, 1000.0, padding=0.0)
    vb.setYRange(-5.0, 5.0, padding=0.0)
    with patch.object(vb, "scaleBy", wraps=vb.scaleBy) as scale:
        event = _WheelEvent(Qt.ControlModifier)
        page.wheelEvent(event)
        assert event.accepted is True
        assert scale.call_args.args[0][1] == 1.0

        page.wheelEvent(_WheelEvent(Qt.NoModifier))
        assert scale.call_args.args[0][0] == 1.0

    page.close()


def test_hint_hides_on_first_sample(qapp):
    page = PlotPage()
    page._place_watermark()
    assert page.hint.isVisible() is True

    page.append_sample([1.0])

    assert page.has_data is True
    assert page.hint.isVisible() is False
    page.close()


def test_enabling_auto_resets_manual_state(qapp):
    page = PlotPage()
    page.auto_scale = False
    page.follow_latest = False
    page._follow_span_ms = 500.0
    page._last_manual_span = 500.0
    page._y_range = (1.0, 2.0)
    page._x_range = (0.0, 500.0)

    page.set_auto_scale(True)

    assert page.auto_scale is True
    assert page.follow_latest is True
    assert page._follow_span_ms is None
    assert page._last_manual_span is None
    assert page._y_range is None
    assert page._x_range is None
    page.close()


def test_legacy_display_points_are_migrated(qapp):
    from vofa.main_window import MainWindow

    settings = QSettings("VOFAFlash", "VOFAFlash")
    previous = settings.value("plot/display_points", None)
    settings.setValue("plot/display_points", 1200)
    try:
        win = MainWindow()
        assert win.display_points == DISPLAY_POINTS
        win.timer.stop()
        win.port_timer.stop()
        win.close()
    finally:
        if previous is None:
            settings.remove("plot/display_points")
        else:
            settings.setValue("plot/display_points", previous)


def test_auto_button_always_refits(qapp):
    from vofa.main_window import MainWindow

    win = MainWindow()
    page = win.current_page()
    page.auto_scale = False
    page.follow_latest = False
    page._follow_span_ms = 500.0
    win.auto_label.blockSignals(True)
    win.auto_label.setChecked(False)
    win.auto_label.blockSignals(False)

    win.force_auto_scale()

    assert win.auto_label.isChecked() is True
    assert page.auto_scale is True
    assert page.follow_latest is True
    assert page._follow_span_ms is None
    win.timer.stop()
    win.port_timer.stop()
    win.close()
