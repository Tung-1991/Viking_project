"""Native Tk metrics must stay stable when an RDP session changes point DPI."""
import tkinter as tk
import os
from pathlib import Path

import customtkinter as ctk
import pytest

from support.tests.ui.test_preview_money_feedback import money_ticket
from viking_v2.dashboard.ui_compat import NativeFontMetrics
from viking_v2.dashboard.windows import StatusLabel, fit_label_text, _window


def pulse(root, milliseconds=40):
    ready = tk.BooleanVar(master=root, value=False)
    root.after(milliseconds, lambda: ready.set(True))
    root.wait_variable(ready)


@pytest.fixture
def native_scale():
    tracker = ctk.ScalingTracker
    previous = tracker.deactivate_automatic_dpi_awareness, tracker.widget_scaling, tracker.window_scaling
    tracker.deactivate_automatic_dpi_awareness = True
    try:
        yield
    finally:
        tracker.deactivate_automatic_dpi_awareness = previous[0]
        ctk.set_widget_scaling(previous[1])
        ctk.set_window_scaling(previous[2])


def assert_fits(label):
    font = NativeFontMetrics(label, label._label.cget("font"))
    assert font.measure(label.cget("text")) <= label.winfo_width(), (
        label.cget("text"), label.cget("font"), label.winfo_width(),
    )


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5])
def test_fitting_uses_the_pixels_tk_renders_after_rdp_change(ui_root, scale, native_scale):
    previous_dpi = ui_root.tk.call("tk", "scaling")
    top = _window(ui_root, "Offline font test")
    try:
        ctk.set_widget_scaling(scale)
        # Large point DPI with unchanged CTk pixel scaling reproduces RDP.
        ui_root.tk.call("tk", "scaling", 2.5)
        top.geometry(f"{int(240 * scale)}x{int(80 * scale)}")
        label = StatusLabel(top, text="100 CP + PHÍ", width=100, height=22,
                            font=("Segoe UI", 12, "bold", "italic"))
        label.place(x=5, y=5)
        pulse(top, 250)
        fit_label_text(label, base_font=("Segoe UI", 12, "bold", "italic"), minimum_size=5)
        assert label._viking_fit_font_size == 12, "This text fits at its original pixel size"
        assert_fits(label)
    finally:
        top.destroy()
        ui_root.tk.call("tk", "scaling", previous_dpi)
        ctk.set_widget_scaling(1.0)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5])
def test_compact_reference_money_refresh_keeps_short_keys_and_geometry(ui_root, tmp_path, mode, scale, native_scale):
    view, _status = money_ticket(tmp_path, mode, quantity="")
    before_theme = ctk.get_appearance_mode()
    ctk.set_appearance_mode("Dark")
    top = _window(ui_root, "Offline preview test")
    try:
        ctk.set_widget_scaling(scale)
        ctk.set_window_scaling(scale)
        top.geometry("720x500+0+0")
        view._build_order_preview_tab(top)
        view._select_preview_tab("TỔNG QUAN")
        view._preview_auto_feedback = {"reason": "CHƯA ĐỦ 100 CP"}
        # Force zero AUTO without changing the calculation of the reference lot.
        view._suggested_order_quantity = lambda *_: (0, 0, False)
        view.preview_order_title.configure(text="MSN · REAL · BUY · MARKET")
        pulse(top, 250)
        assert view._preview_page_layout == "compact_overview"
        assert view.preview_cash_title.winfo_ismapped()
        configured = []
        for label in (view.preview_cash_title, view.preview_cash_value):
            label.bind("<Configure>", lambda event: configured.append(event.widget), add="+")
        geometry = None
        for _ in range(5):
            view._update_order_preview()
            pulse(top)
            assert view.preview_cash_title.cget("text") == "100 CP"
            assert view.preview_fee_title.cget("text") == "PHÍ"
            assert view.preview_cash_title._viking_full_metric_key == "100 CP + PHÍ"
            widgets = (view.preview_cash_title, view.preview_cash_value, view.preview_order_title,
                       view.preview_status_reason, view.preview_health_group)
            current = tuple((w.winfo_x(), w.winfo_y(), w.winfo_width(), w.winfo_height()) for w in widgets)
            assert geometry is None or current == geometry, (geometry, current)
            geometry = current
            for label in (view.preview_cash_title, view.preview_cash_value):
                assert_fits(label)
            assert view.preview_cash_title.winfo_rootx() + view.preview_cash_title.winfo_width() <= view.preview_cash_value.winfo_rootx()
            assert view.preview_order_title.winfo_rooty() + view.preview_order_title.winfo_height() <= view.preview_status_reason.winfo_rooty()
        # The timer pulses above must complete and fitting must stop scheduling
        # new geometry events after the first refresh.
        assert len(configured) <= 6
        if os.environ.get("VIKING_CAPTURE_UI") == "1":
            import ctypes
            from PIL import ImageGrab
            directory = Path(__file__).resolve().parents[3] / ".artifacts" / "preview-ui"
            directory.mkdir(parents=True, exist_ok=True)
            hwnd = ctypes.windll.user32.GetParent(top.winfo_id())
            ImageGrab.grab(window=hwnd).save(directory / f"compact-{mode}-{scale}.png")
        # Changing tab/width must restore the long label only in the wide layout.
        view._select_preview_tab("LỆNH")
        view._update_order_preview()
        pulse(top)
        assert view.preview_cash_title.cget("text") == "100 CP + PHÍ"
        assert view.queue.list_all() == []
        assert view.trade_state.list_cycles() == []
    finally:
        top.destroy()
        ctk.set_widget_scaling(1.0)
        ctk.set_appearance_mode(before_theme)
