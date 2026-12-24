"""Related regression cases; fixtures and assertions are preserved."""
from pathlib import Path
import os
import subprocess
import sys
import pytest
import importlib.util


@pytest.mark.parametrize("stage,expected", [("import", 130), ("constructor", 130), ("mainloop", 0)])
def test_ctrl_c_is_clean_during_import_constructor_and_mainloop(monkeypatch, stage, expected):
    import builtins
    import customtkinter as ctk
    from types import SimpleNamespace
    import viking_v2.main as entry
    import viking_v2.dashboard.window as window

    closed = []

    def interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(ctk, "set_appearance_mode", lambda *_: None)
    monkeypatch.setattr(ctk, "set_default_color_theme", lambda *_: None)
    if stage == "import":
        native_import = builtins.__import__

        def import_module(name, *args, **kwargs):
            if name == "dashboard.window":
                raise KeyboardInterrupt
            return native_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", import_module)
    elif stage == "constructor":
        monkeypatch.setattr(window, "VikingApp", interrupt)
    else:
        monkeypatch.setattr(window, "VikingApp", lambda **_: SimpleNamespace(
            mainloop=interrupt, winfo_exists=lambda: True, close=lambda: closed.append(True)))
    assert entry.main([]) == expected
    assert closed == ([True] if stage == "mainloop" else [])


# app startup
STARTUP_SMOKE = r'''
import os
import time
import socket
import tempfile
from pathlib import Path
import subprocess
import tkinter as tk
import dotenv

dotenv.load_dotenv = lambda *args, **kwargs: False
for key in list(os.environ):
    if key.startswith(("DNSE_", "TELE_", "TELEGRAM_")):
        os.environ.pop(key, None)

def forbidden(*args, **kwargs):
    raise AssertionError("Startup smoke must not access network or launch services")

socket.socket.connect = socket.socket.connect_ex = forbidden
socket.create_connection = forbidden

import customtkinter as ctk
subprocess.Popen = forbidden
import viking_v2.config as config
config.VIKING_MODE = False  # This probe exercises the inherited trading dashboard with local fakes.

with tempfile.TemporaryDirectory(prefix="money-hunter-startup-") as directory:
    root = Path(directory)
    config.RUNTIME_ROOT = root
    config.ACCOUNTS_ROOT = root / "accounts"
    config.ENV_PATH = root / ".env"
    config.update_env.__defaults__ = (config.ENV_PATH,)
    config.save_settings(config.AppSettings(
        paper_mode=os.environ.get("STARTUP_SMOKE_MODE", "PAPER") == "PAPER",
    ), "PAPER")

    from viking_v2.dashboard.window import TradingDashboard as VikingApp
    from viking_v2.connections.dnse.client import DNSEClient
    from viking_v2.connections.window import ConnectionPopup
    from viking_v2.rules.window import RuleSettingsPopup
    from viking_v2.backtest.window import BacktestPopup
    from viking_v2.dashboard.windows import _HoverHint

    DNSEClient.connect = lambda self: None
    # Keep actual constructor, widget creation and rendering. Disable only
    # scheduled service/broker I/O, never the layout under test.
    for name in ("_start_services", "_poll_runtime", "_process_orders", "_refresh_snapshots"):
        setattr(VikingApp, name, lambda self: None)
    ctk.set_appearance_mode("Dark")
    ctk.set_widget_scaling(float(os.environ.get("STARTUP_SMOKE_SCALING", "1.0")))
    app = VikingApp(account_id="PAPER")
    assert app.right.master is app
    assert app.left._parent_frame.master is app
    assert not hasattr(app, "_layout_viewport")
    callback_errors = []
    app.report_callback_exception = lambda *args: callback_errors.append(args)
    popups = []
    try:
        assert app.bridge.root.is_relative_to(root)
        from viking_v2.branding import git_revision, footer_text
        assert app.brand_label.cget("text") == footer_text(git_revision())
        assert app.brand_label.cget("text").startswith("VIKING V1.0 - ")
        assert not app.bridge.read_config().bot_enabled
        assert app.mode.get() == ("PAPER" if config.VIKING_MODE else os.environ.get("STARTUP_SMOKE_MODE", "PAPER"))
        assert "ⓘ" in app.info_title.cget("text")
        assert app.log_tabview.get() == "PREVIEW"
        assert app._preview_active_tab == "TỔNG QUAN"
        assert app.preview_tab_selector.get() == "TỔNG QUAN"
        app.update_idletasks()
        from viking_v2.dashboard.ui_compat import NativeFontMetrics
        assert NativeFontMetrics(app.brand_label, app.brand_label._label.cget("font")).measure(
            app.brand_label.cget("text")) <= app.brand_label.winfo_width()
        # Native Tk typing must survive periodic AUTO refreshes. CTkEntry's
        # programmatic insert() hides the placeholder bug, so use the inner Tk
        # widget just as Tk's keyboard class binding does.
        old_preview_checks = app._preview_entry_checks
        app._preview_entry_checks = lambda *_args, **_kwargs: {
            "order_budget": 7_500_000, "available_cash": 50_000_000, "nav": 50_000_000,
        }
        for book in ("REAL", "PAPER"):
            app.mode.set(book)
            app.quantity.delete(0, tk.END)
            app.quantity._entry.event_generate("<FocusOut>")
            app._suggested_order_quantity(74.2, {})
            assert app.quantity.cget("state") == "normal"
            assert app.quantity.get() == ""
            assert app.quantity.cget("placeholder_text") == "100 CP"
            app.quantity._entry.event_generate("<FocusIn>")
            assert app.quantity._viking_editing
            for _refresh in range(3):
                app._suggested_order_quantity(74.2, {})
                assert app.quantity._entry.get() == ""
            for digit in "200":
                app.quantity._entry.insert(tk.END, digit)
                app.quantity._entry.event_generate("<KeyRelease>")
                app._suggested_order_quantity(74.2, {})
            assert app.quantity.get() == "200"
            assert app.quantity._viking_title_widget.cget("text") == "KL · TAY"
            # Removing the final digit while focused must not restore a
            # placeholder that swallows the next native keystroke.
            app.quantity._entry.delete(0, tk.END)
            app._suggested_order_quantity(74.2, {})
            assert app.quantity._entry.get() == ""
            app.quantity._entry.insert(0, "300")
            app._suggested_order_quantity(74.2, {})
            assert app.quantity.get() == "300"
            app.quantity._entry.delete(0, tk.END)
            app.quantity._entry.event_generate("<FocusOut>")
            app._suggested_order_quantity(74.2, {})
            assert not app.quantity._viking_editing
            assert app.quantity.get() == ""
            assert app.quantity._viking_title_widget.cget("text") == "KL · AUTO"
        app._preview_entry_checks = old_preview_checks
        # The visible money/fee must match the capital guard, not the last-price
        # estimate, including native labels and both book-specific fee sources.
        from viking_v2.dashboard.view import _compact_vnd
        saved_settings = app.settings.to_dict()
        saved_read_status = app.bridge.read_status
        saved_cached_fee = app._cached_fee_rate
        app.settings.priority_symbols = ["MSN", "CTS", "HDB", "IDC"]
        app.settings.priority_capital_enabled = True
        app.settings.priority_total_capital = 50_000_000
        app.settings.priority_allocations = {symbol: {
            "limit_vnd": (5 if symbol == "IDC" else 15) * 1_000_000, "use_pct": 100,
        } for symbol in app.settings.priority_symbols}
        status = {"market_status": "CLOSED", "ticks": {"MSN": {
            "symbol": "MSN", "price": 74.2, "ceiling_price": 79.3, "timestamp": time.time(),
        }}}
        app.bridge.read_status = lambda: status
        app._cached_fee_rate = lambda *_args: .0012
        app._fee_rates[("MSN", "BUY")] = .0012
        app.symbol.set("MSN")
        app._current_tick_price = 74.2
        app.quantity.delete(0, tk.END)
        app.quantity.insert(0, "200")
        app._select_info_tab("PREVIEW")
        app.update()
        settled_money = tk.BooleanVar(master=app, value=False)
        app.after(250, lambda: settled_money.set(True))
        app.wait_variable(settled_money)
        for book in ("REAL", "PAPER"):
            app.mode.set(book)
            app.order_type.set("MARKET")
            app.snapshots[book] = ({"equity": 50_000_000, "availableCash": 50_000_000}, [], [])
            app._update_order_preview()
            total = 15_860_000 * (1 + (.0012 if book == "REAL" else config.PAPER_BUY_FEE_RATE))
            assert app.lbl_order_value.cget("text") == f"{total:,.0f} ₫"
            assert app.preview_cash_value.cget("text") == _compact_vnd(total)
            assert app.lbl_fee_preview.cget("text") == app.preview_fee_value.cget("text")
            assert "79,300" in app._ticket_money_hint()
            assert " + phí " in app._ticket_money_hint()
            assert "không cộng lần nữa" in app._ticket_fee_hint()
            app.update_idletasks()
            if os.environ.get("VIKING_CAPTURE_UI") == "1":
                from PIL import ImageGrab
                import ctypes
                capture_dir = Path.cwd() / ".artifacts" / "ui-review"
                capture_dir.mkdir(parents=True, exist_ok=True)
                hwnd = ctypes.windll.user32.GetParent(app.winfo_id())
                ImageGrab.grab(window=hwnd).save(capture_dir / f"money-{book}-{os.environ['STARTUP_SMOKE_SCALING']}.png")
            # Check native money labels fit without extra rows/wrapping.
            from tkinter import font as tkfont
            for label in (app.lbl_order_value, app.preview_cash_value, app.preview_fee_value):
                font = tkfont.Font(root=app, font=label._label.cget("font"))
                assert font.measure(label.cget("text")) <= label.winfo_width(), (
                    label.cget("text"), font.measure(label.cget("text")), label.winfo_width(),
                    [(ancestor.winfo_class(), ancestor.winfo_width(), ancestor.winfo_height(), ancestor.winfo_ismapped())
                     for ancestor in (label.master, label.master.master, app.preview_container, app.log_tabview, app)])
            app.order_type.set("LO")
            app.price.delete(0, tk.END)
            app.price.insert(0, "74,200")
            app._update_order_preview()
            assert "giá LO" in app._ticket_money_hint()
        app.settings = config.AppSettings.from_dict(saved_settings)
        app.bridge.read_status = saved_read_status
        app._cached_fee_rate = saved_cached_fee
        app.snapshots = {}
        app.mode.set("REAL")
        app._paint_account()
        app.update_idletasks()
        font = tkfont.Font(root=app, font=app.lbl_equity._label.cget("font"))
        assert app.lbl_equity.cget("text") == "CHỜ TÀI KHOẢN"
        assert font.measure(app.lbl_equity.cget("text")) <= app.lbl_equity.winfo_width()
        # A fitted loading message must not leave numeric NAV stuck at the
        # smallest font when account data arrives or the amount changes.
        for balance, positions, expected in (
            ({"stock": {"totalCash": 2192, "availableCash": 2192, "totalDebt": 0}}, [], "2,192 ₫"),
            ({"stock": {"totalCash": 36392140, "availableCash": 36390023, "totalDebt": 0}},
             [{"symbol": "HDB", "openQuantity": 600, "marketPrice": 22600, "price_unit": "VND"}], "49,952,140 ₫"),
        ):
            app.snapshots["REAL"] = (balance, positions, [])
            app._paint_account()
            app.update_idletasks()
            app._paint_account()
            app.update_idletasks()
            assert app.lbl_equity.cget("text") == expected
            assert abs(app.lbl_equity.cget("font")[1]) >= 26, app.lbl_equity.cget("font")
            font = tkfont.Font(root=app, font=app.lbl_equity._label.cget("font"))
            assert font.measure(expected) <= app.lbl_equity.winfo_width()
            if os.environ.get("VIKING_CAPTURE_UI") == "1":
                settled_nav = tk.BooleanVar(master=app, value=False)
                app.after(200, lambda: settled_nav.set(True))
                app.wait_variable(settled_nav)
                ImageGrab.grab(window=hwnd).save(capture_dir / f"nav-{expected.split()[0]}-{os.environ['STARTUP_SMOKE_SCALING']}.png")
        app.snapshots = {}
        # Exercise the actual clickable HEALTH icon; isolate the clipboard so
        # this offline test never reads or overwrites the user's clipboard.
        copied = []
        original_clear, original_append = app.clipboard_clear, app.clipboard_append
        app.clipboard_clear = copied.clear
        app.clipboard_append = copied.append
        app.preview_health_hint._label.event_generate("<Button-1>")
        app.update_idletasks()
        assert copied and "Bấm ⓘ cạnh HEALTH" in copied[0]
        assert app.preview_health_hint.cget("text") == "✓"
        app.clipboard_clear, app.clipboard_append = original_clear, original_append
        app.quantity.delete(0, tk.END)
        app.order_type.set("MARKET")
        app.mode.set(os.environ.get("STARTUP_SMOKE_MODE", "PAPER"))
        for tab in ("Manual", "Bot", "PREVIEW"):
            app._select_info_tab(tab)
            app.update()
            assert app.log_tabview.get() == tab
            for name in ("PREVIEW", "Manual", "Bot"):
                assert app.log_tabview.tab(name).winfo_ismapped() == (name == tab)
            assert app.preview_health_group.master is app.info_panel
            assert app.preview_health_group.winfo_ismapped()
            assert app.preview_health_group.winfo_y() >= app.log_tabview.winfo_y() + app.log_tabview.winfo_height()
            assert app.preview_tab_selector.master is app.info_header
            assert app.preview_tab_selector.winfo_ismapped() == (tab == "PREVIEW")
        assert app.preview_rule_sell_ema_key.cget("text").startswith("E EXIT")
        selectors = (app.info_title, app.preview_tab_selector, app.info_tab_selector, app.info_collapse_button)
        for left, right in zip(selectors, selectors[1:]):
            assert left.winfo_rootx() + left.winfo_width() <= right.winfo_rootx()
        assert not hasattr(app, "preview_scroll")
        for page in ("LỆNH", "HỆ THỐNG", "TỔNG QUAN", "LỆNH"):
            app._select_preview_tab(page)
            app.update()
            assert app._preview_active_tab == page
            page_widget = app.preview_pages[page]
            assert page_widget.master.winfo_children()[-1] is page_widget
            for label in ((app.preview_rule_reason, app.preview_rule_phase3_detail, app.preview_rule_cross_detail)
                          if page == "HỆ THỐNG" else (app.preview_entry_value, app.preview_tp_value, app.preview_exit_detail,
                                                     app.preview_rule_reason, app.preview_ema_entry_gate)
                          if page == "TỔNG QUAN" else (app.preview_entry_value, app.preview_tp_value, app.preview_exit_detail)):
                assert label.winfo_rooty() + label.winfo_height() <= app.preview_health_group.winfo_rooty()
                assert label.winfo_rooty() + label.winfo_height() <= label.master.winfo_rooty() + label.master.winfo_height(), (
                    page, label.cget("text"), label.winfo_y(), label.winfo_height(), label.master.winfo_height())
            if os.environ.get("VIKING_CAPTURE_UI") == "1":
                repainted = tk.BooleanVar(master=app, value=False)
                app.after(150, lambda: repainted.set(True))
                app.wait_variable(repainted)
                hwnd = ctypes.windll.user32.GetParent(app.winfo_id())
                ImageGrab.grab(window=hwnd).save(capture_dir / f"preview-{page}-{os.environ['STARTUP_SMOKE_SCALING']}.png")
        app._set_info_panel_collapsed(True)
        app.update_idletasks()
        assert app.preview_health_group.winfo_ismapped()
        assert app.preview_health_group.winfo_y() + app.preview_health_group.winfo_height() <= app.info_panel.winfo_height()
        app._set_info_panel_collapsed(False)
        app.update()
        for label in (app.preview_tp_value, app.preview_sl_value, app.preview_atr,
                      app.preview_normal_value, app.preview_exit_value):
            card = label.master
            assert max(child.winfo_y() + child.winfo_height() for child in card.winfo_children()) <= card.winfo_height()
        for label in (app.preview_health_title, app.preview_health_token):
            font = NativeFontMetrics(label, label._label.cget("font"))
            assert font.measure(label.cget("text")) <= label._label.winfo_width(), (
                label.cget("text"), font.measure(label.cget("text")), label._label.winfo_width())
        app._set_log_unread("bot", True)
        app._set_log_unread("manual", True)
        app._select_info_tab("Bot")
        app._select_info_tab("Manual")
        app._select_info_tab("PREVIEW")
        for mode in ("REAL", "PAPER"):
            app.mode.set(mode)
            app._refresh_full_order_preview({})
            assert f" {mode} " in app.preview_order_title.cget("text")
            settings_before = app.settings.to_dict()
            app.preview_p1_swap.invoke()
            assert app._preview_p1_alternate
            app.preview_p1_swap.invoke()
            assert not app._preview_p1_alternate
            assert app.settings.to_dict() == settings_before
            assert app.mode.get() == mode
        hint = _HoverHint(app.info_title, "PREVIEW / Manual / Bot", placement="inside")
        hint._show()
        assert hint.popup is not None
        hint._hide()
        # The new diagnostics use existing labels only. Exercise native hover
        # text at both CTk scalings without live services or account credentials.
        saved_read_status = app.bridge.read_status
        app.bridge.read_status = lambda: {
            "market_status": "OPEN", "ticks": {"MSN": {
                "symbol": "MSN", "price": 74.4, "timestamp": time.time(), "source": "WS",
            }},
        }
        app.symbol.set("MSN")
        health_cells = len(app.preview_health_trade.master.grid_slaves())
        assert health_cells == 7
        for widget, callback in (
            (app.preview_health_hint, app._api_health_hint),
            (app.preview_health_trade, app._quote_health_hint),
            (app.preview_live_value, app._quote_health_hint),
            (app.preview_route_value, app._order_lifecycle_hint),
            (app.preview_rule_reason, app._rule_decision_hint),
        ):
            hint = _HoverHint(widget, callback, placement="inside")
            hint._show()
            assert hint.popup is not None and hint.popup.body.get("1.0", "end-1c")
            app.update_idletasks()
            assert hint.popup.winfo_x() >= 0 and hint.popup.winfo_y() >= 0
            assert hint.popup.winfo_width() <= app.winfo_width()
            assert hint.popup.winfo_height() <= app.winfo_height()
            hint._hide()
        assert len(app.preview_health_trade.master.grid_slaves()) == health_cells
        app.bridge.read_status = saved_read_status
        popups.append(RuleSettingsPopup(app, app.settings, app.account_id, lambda: None))
        popups.append(ConnectionPopup(app, app.settings, app.account_id, app.real, lambda: None))
        popups.append(BacktestPopup(app, app.settings, None))
        app.update_idletasks()
        settled = tk.BooleanVar(master=app, value=False)
        app.after(1000, lambda: settled.set(True))
        app.wait_variable(settled)
        assert not callback_errors, callback_errors
        assert not app.queue.list_all()
        assert not app.bridge.read_config().bot_enabled
    finally:
        for popup in popups:
            closer = getattr(popup, "close", None) or getattr(popup, "_close", None)
            if callable(closer) and popup.top.winfo_exists():
                closer()
        app.close()
        for handler in app.logger.handlers:
            handler.close()
        app.logger.handlers.clear()
print("STARTUP_SMOKE_OK")
'''


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("scaling", ["1.0", "1.5"])
def test_actual_app_startup_tabs_and_popups_without_live_services(mode, scaling):
    project = Path(__file__).resolve().parents[3]
    result = subprocess.run(
        [sys.executable, "-B", "-c", STARTUP_SMOKE], cwd=project,
        env={**os.environ, "STARTUP_SMOKE_MODE": mode, "STARTUP_SMOKE_SCALING": scaling},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=40,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "STARTUP_SMOKE_OK" in result.stdout


# ui dpi reconnect
DPI_PROBE = r'''
        import faulthandler
        from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
        original_dpi_reader = ScalingTracker.__dict__["get_window_dpi_scaling"]
        original_point_scale = float(app.tk.call("tk", "scaling"))
        baseline = (app._current_width, app._current_height)
        try:
            for step, dpi in enumerate((1.0, 1.5, 1.25, 2.0, 1.0, 1.5, 1.25, 2.0, 1.0)):
                print("DPI_BEGIN", step, dpi, flush=True)
                faulthandler.dump_traceback_later(10, repeat=True)
                # RDP may update Tk points separately from CTk's monitor DPI.
                app.tk.call("tk", "scaling", 3.0 if step % 2 else 1.0)
                ScalingTracker.get_window_dpi_scaling = classmethod(lambda cls, window, value=dpi: value)
                from viking_v2.dashboard.display import _visible
                from viking_v2.dashboard.ui_compat import NativeFontMetrics
                pulses = []
                measuring = [True]
                pulse_timer = [None]
                started = time.monotonic()
                def pulse():
                    pulses.append(time.monotonic() - started)
                    if measuring[0]:
                        pulse_timer[0] = app.after(20, pulse)
                pulse()
                ScalingTracker.check_dpi_scaling()
                synchronous = time.monotonic() - started
                app._select_info_tab("PREVIEW")
                app.event_generate("<Button-1>", x=5, y=5)
                deadline = started + 5
                while True:
                    heartbeat = tk.BooleanVar(master=app, value=False)
                    app.after(20, lambda: heartbeat.set(True))
                    app.wait_variable(heartbeat)
                    assert time.monotonic() < deadline, (step, dpi, "DPI did not settle", [
                        (window.title(), window.state(), window._get_window_scaling(),
                         len(getattr(window, "_viking_paints", {})),
                         getattr(window, "_viking_geometry_pending", False))
                        for window in ScalingTracker.window_widgets_dict])
                    windows = [window for window in ScalingTracker.window_widgets_dict if _visible(window)]
                    if all(window._get_window_scaling() == dpi * ScalingTracker.window_scaling
                           and not getattr(window, "_viking_paints", {}) for window in windows):
                        break
                # Let the normal loop interleave layout and input. A forced
                # update_idletasks() would turn all pending idle work into a
                # single synchronous callback, unlike the production path.
                layout_idle = tk.BooleanVar(master=app, value=False)
                app.after_idle(lambda: layout_idle.set(True))
                app.wait_variable(layout_idle)
                elapsed = time.monotonic() - started
                measuring[0] = False
                if pulse_timer[0] is not None:
                    app.after_cancel(pulse_timer[0])
                gaps = [b - a for a, b in zip([0, *pulses], [*pulses, elapsed])]
                faulthandler.cancel_dump_traceback_later()
                print("DPI_STEP", step, dpi, "sync_ms", round(synchronous * 1000, 1),
                      "layout_settle_ms", round(elapsed * 1000, 1), "max_input_gap_ms", round(max(gaps) * 1000, 1),
                      "logical_size", (app._current_width, app._current_height), flush=True)
                assert max(gaps) < 1, (step, dpi, gaps)
                # Native table fonts scale once even when Tk point DPI changes.
                from tkinter import ttk
                from viking_v2.dashboard.tables import running_font, running_row_height
                for tree in app.trees.values():
                    if hasattr(tree, "_viking_running_scaling"):
                        font = running_font(app)
                        linespace = int(app.tk.call("font", "metrics", font, "-linespace"))
                        height = int(ttk.Style(tree).lookup(str(tree.cget("style")), "rowheight"))
                        assert height == running_row_height(app), (step, dpi, height, linespace)
                        assert 0 <= height - 3 * linespace <= round(10 * ScalingTracker.get_widget_scaling(app))
                preload = app._rule_settings_popup
                if preload and not preload._has_been_shown:
                    assert preload.top.attributes("-alpha") == 0
            # Returning to 100% must not retain the oversized intermediate layout.
            assert abs(app._current_width - baseline[0]) < 2, (baseline, app._current_width)
            assert abs(app._current_height - baseline[1]) < 2, (baseline, app._current_height)
            assert not callback_errors, callback_errors
        finally:
            ScalingTracker.get_window_dpi_scaling = original_dpi_reader
            app.tk.call("tk", "scaling", original_point_scale)
            faulthandler.cancel_dump_traceback_later()
'''


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_remote_like_dpi_changes_and_clicks_preserve_responsiveness_and_size(mode):
    project = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location("startup_harness", project / "support/tests/ui/test_app_startup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    marker = "        assert not callback_errors, callback_errors\n"
    assert module.STARTUP_SMOKE.count(marker) == 1
    script = module.STARTUP_SMOKE.replace(marker, DPI_PROBE + marker)
    artifacts = project / ".artifacts" / "ui-display"
    artifacts.mkdir(parents=True, exist_ok=True)
    output_path = artifacts / f"{mode.lower()}_output.txt"
    try:
        result = subprocess.run([sys.executable, "-B", "-c", script], cwd=project,
                                env={**os.environ, "STARTUP_SMOKE_MODE": mode, "STARTUP_SMOKE_SCALING": "1.0"},
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=65)
    except subprocess.TimeoutExpired as error:
        def decoded(value):
            return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value or ""
        output_path.write_text(decoded(error.stdout) + decoded(error.stderr), encoding="utf-8")
        raise AssertionError(f"UI probe exceeded 65 seconds; stack saved in {output_path}") from None
    output_path.write_text(result.stdout + result.stderr, encoding="utf-8")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "STARTUP_SMOKE_OK" in result.stdout


def test_draw_failure_restores_normal_tk_idle_processing(ui_root):
    import customtkinter as ctk
    from viking_v2.dashboard.ui_compat import _without_idle_flush
    scrollbar = ctk.CTkScrollbar(ui_root)
    handled = []
    try:
        scrollbar._canvas.after_idle(lambda: handled.append(True))
        def failing_draw(widget):
            widget._canvas.update_idletasks()
            assert handled == []
            raise ValueError("offline drawing failure")
        with pytest.raises(ValueError, match="offline drawing failure"):
            _without_idle_flush(failing_draw)(scrollbar)
        scrollbar._canvas.update_idletasks()
        assert handled == [True]
    finally:
        scrollbar.destroy()
