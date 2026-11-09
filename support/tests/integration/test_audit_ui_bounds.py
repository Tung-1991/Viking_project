"""Native Protect/E bounds across window resizes and four Windows DPI scales."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from support.tests.ui.test_app_startup import STARTUP_SMOKE
from support.tests.ui.test_preview_money_feedback import PROBE


BOUNDS = r'''
        app.geometry(os.environ["AUDIT_UI_SIZE"] + "+0+0")
        app._update_order_preview()
        settled = tk.BooleanVar(master=app, value=False)
        # Let CTk's deferred font/DPI callbacks settle after the native resize.
        app.after(1000, lambda: settled.set(True))
        app.wait_variable(settled)
        from copy import deepcopy
        settings_before = deepcopy(app.settings.to_dict())
        initial_size = os.environ["AUDIT_UI_SIZE"]
        alternate_size = "1440x900" if initial_size == "1080x700" else "1080x700"
        for size in (initial_size, alternate_size, initial_size):
            app.geometry(size + "+0+0")
            settled.set(False)
            app.after(1000, lambda: settled.set(True))
            app.wait_variable(settled)
            for fields in app._preview_level_cards:
                for label in fields:
                    bottom = label.winfo_rooty() + label.winfo_height()
                    ancestor = label.master
                    while ancestor is not app:
                        limit = ancestor.winfo_rooty() + ancestor.winfo_height()
                        assert bottom <= limit, (size, label.cget("text"), bottom, limit, ancestor.winfo_class())
                        ancestor = ancestor.master
            # Layout refresh must settle rather than grow the fixed panel on
            # every callback, including after shrinking the window again.
            heights = []
            for _ in range(4):
                app._layout_preview_pages()
                settled.set(False)
                app.after(100, lambda: settled.set(True))
                app.wait_variable(settled)
                heights.append(app.info_panel.cget("height"))
            assert heights[-1] == heights[-2], (size, heights)
        assert app.settings.to_dict() == settings_before
        assert not app.queue.list_all() and not app.trade_state.list_cycles()
        from support.tests.signals.test_va_scan_cycle import observe, START, CROSS, BUY
        from viking_v2.models import OrderIntent
        from viking_v2.rules.ema_memory import consume_cross
        import viking_v2.dashboard.panels as panels
        panels.market_now = lambda: BUY
        row = observe(observe({}, False, START), True, CROSS)
        order = OrderIntent.create("HDB", "BUY", 200, "LO", execution_mode=app.mode.get(),
                                   details={"session_ema_cross": row})
        original_orders = app.queue.list_all
        try:
            for state in ("legacy", "filled", "pending", "working", "unknown"):
                evidence = {**row, "used": True} if state == "legacy" else (
                    consume_cross(row, now=BUY, order_id="OFFLINE-BUY") if state == "filled" else row)
                order.status = {"pending": "PENDING", "working": "WORKING", "unknown": "UNKNOWN"}.get(state, "PENDING")
                app.queue.list_all = lambda: [order] if state in {"pending", "working", "unknown"} else []
                app._render_ema_cross_preview({"ema_cross": evidence})
                app.update_idletasks()
                app._fit_phase2_row()
                app.update_idletasks()
                for label in (app.preview_ema_entry_gate, app.preview_rule_cross_counts, app.preview_rule_cross):
                    font = NativeFontMetrics(label, label._label.cget("font"))
                    assert font.measure(label.cget("text")) <= label.winfo_width(), (
                        state, label.cget("text"), font.measure(label.cget("text")), label.winfo_width())
                    assert label.winfo_x() + label.winfo_width() <= label.master.winfo_width()
                if state == "legacy" and os.environ.get("EMA_STATUS_CAPTURE"):
                    repainted = tk.BooleanVar(master=app, value=False)
                    app.after(250, lambda: repainted.set(True))
                    app.wait_variable(repainted)
                    from PIL import ImageGrab
                    import ctypes
                    capture = Path(os.environ["EMA_STATUS_CAPTURE"])
                    capture.mkdir(parents=True, exist_ok=True)
                    hwnd = ctypes.windll.user32.GetParent(app.winfo_id())
                    ImageGrab.grab(window=hwnd).save(capture / (
                        f"ema-fee-{os.environ['STARTUP_SMOKE_MODE']}-{os.environ['AUDIT_UI_DPI']}-{os.environ['AUDIT_UI_SIZE']}.png"))
        finally:
            app.queue.list_all = original_orders
        assert not callback_errors, callback_errors
'''


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("dpi", ["1.0", "1.25", "1.5", "2.0"])
@pytest.mark.parametrize("size", ["1080x700", "1440x900"])
def test_native_protect_and_exit_details_fit_existing_panel(mode, dpi, size):
    prefix = STARTUP_SMOKE.split('        # Native Tk typing must survive periodic AUTO refreshes.')[0]
    cleanup = STARTUP_SMOKE[STARTUP_SMOKE.rindex('    finally:\n        for popup in popups:'):]
    script = prefix + PROBE + BOUNDS + cleanup
    script = script.replace('    app = VikingApp(account_id="PAPER")', '''    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    ScalingTracker.get_window_dpi_scaling = classmethod(lambda cls, window: float(os.environ["AUDIT_UI_DPI"]))
    app = VikingApp(account_id="PAPER")''', 1)
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=Path(__file__).resolve().parents[3],
        env={**os.environ, "STARTUP_SMOKE_MODE": mode, "STARTUP_SMOKE_SCALING": "1.0",
             "AUDIT_UI_DPI": dpi, "AUDIT_UI_SIZE": size},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
