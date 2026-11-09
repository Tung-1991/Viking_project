"""Related regression cases; fixtures and assertions are preserved."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import pytest


# rule button loading
RULE_BUTTON_PROBE = r'''
        # This case measures a cold click; hidden preload has separate tests.
        # Slow native mapping can otherwise finish preload before this click.
        app._cancel_rule_preload()
        app.update()
        assert app.winfo_ismapped()
        initial_settings = app.settings.to_dict()
        window_count = sum(isinstance(child, ctk.CTkToplevel) for child in app.winfo_children())
        pulses = []
        measuring = [True]
        started = time.monotonic()
        def input_pulse():
            popup = app._rule_settings_popup
            pulses.append((time.monotonic() - started, bool(popup and popup._building)))
            if measuring[0]:
                app.after(50, input_pulse)
        app.after(50, input_pulse)
        app.after(0, app._rule_settings)  # a second click arriving during construction
        app._rule_settings()
        popup = app._rule_settings_popup
        assert popup.save_button.cget("state") == "disabled"
        assert popup._building
        deadline = time.monotonic() + 12
        while popup._building:
            assert time.monotonic() < deadline, popup.status.cget("text")
            ready = tk.BooleanVar(master=app, value=False)
            app.after(20, lambda: ready.set(True))
            app.wait_variable(ready)
        measuring[0] = False
        gaps = [b - a for a, b in zip([0, *[p[0] for p in pulses]], [p[0] for p in pulses])]
        assert any(loading for _, loading in pulses), pulses
        assert max(gaps) < 2, gaps
        print("RULE_BUTTON_READY", os.environ.get("STARTUP_SMOKE_MODE"),
              os.environ.get("RULE_BUTTON_DPI"), round(time.monotonic() - started, 3),
              "max_input_gap", round(max(gaps), 3), flush=True)
        assert popup.save_button.cget("state") == "normal"
        assert popup.buy_ema_fast.get() and popup.sell_ema_fast.get() and popup.sell_wait_policy.get()
        assert sum(isinstance(child, ctk.CTkToplevel) for child in app.winfo_children()) == window_count + 1
        app._rule_settings()
        assert app._rule_settings_popup is popup
        assert app.settings.to_dict() == initial_settings
        assert not app.queue.list_all()
        assert not app.bridge.read_config().bot_enabled
        assert not callback_errors, callback_errors
        popup._close()
        app._rule_settings_popup = None
'''


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("dpi", ["1.0", "1.5", "2.0"])
def test_rule_button_loading_yields_reuses_popup_and_keeps_settings_and_orders(mode, dpi):
    project = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location("rule_button_harness", project / "support/tests/ui/test_app_startup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    marker = '        # Native Tk typing must survive periodic AUTO refreshes.'
    cleanup = module.STARTUP_SMOKE[module.STARTUP_SMOKE.rindex('    finally:\n        for popup in popups:'):]
    script = module.STARTUP_SMOKE.split(marker)[0] + RULE_BUTTON_PROBE + cleanup
    script = script.replace('    app = VikingApp(account_id="PAPER")', '''    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    ScalingTracker.get_window_dpi_scaling = classmethod(lambda cls, window: float(os.environ["RULE_BUTTON_DPI"]))
    app = VikingApp(account_id="PAPER")''', 1)
    artifacts = project / ".artifacts/rule_first_paint_20261012"
    artifacts.mkdir(parents=True, exist_ok=True)
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=project,
                            env={**os.environ, "STARTUP_SMOKE_MODE": mode, "STARTUP_SMOKE_SCALING": "1.0",
                                 "RULE_BUTTON_DPI": dpi}, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=30)
    (artifacts / f"app_{mode.lower()}_{dpi}.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    assert result.returncode == 0, result.stdout + result.stderr


# rule preload startup
PRELOAD_PROBE = r'''
        import sys
        app.update()
        assert app.winfo_ismapped()
        settings_before = app.settings.to_dict()
        runtime_before = app.bridge.read_config().to_dict()
        focus_calls = []
        read_calls = []
        app.trade_state.loss_blocks = lambda mode: read_calls.append(mode) or []
        app._set_tool_popup_state = lambda name, visible: focus_calls.append((name, visible))
        app.quantity._entry.focus_force()
        app.update()
        initial_focus = app.focus_get()
        pulses = []
        measuring = [True]
        started = time.monotonic()
        def pulse():
            pulses.append(time.monotonic() - started)
            if measuring[0]:
                app.after(50, pulse)
        app.after(50, pulse)
        deadline = time.monotonic() + 12
        while app._rule_settings_popup is None or app._rule_settings_popup._building:
            assert time.monotonic() < deadline, "Automatic warmup did not complete"
            settled = tk.BooleanVar(master=app, value=False)
            app.after(20, lambda: settled.set(True))
            app.wait_variable(settled)
        measuring[0] = False
        popup = app._rule_settings_popup
        if sys.platform == "win32":
            assert popup.top.attributes("-alpha") == 0
            assert popup.top.attributes("-disabled") and popup.top.attributes("-toolwindow")
        else:
            assert popup.top.state() == "withdrawn" and not popup.top.winfo_ismapped()
        assert not popup._has_been_shown
        assert not read_calls and not focus_calls
        assert app.focus_get() is initial_focus
        assert popup.buy_ema_fast.get() and popup.sell_ema_fast.get() and popup.sell_wait_policy.get()
        assert app.settings.to_dict() == settings_before
        assert app.bridge.read_config().to_dict() == runtime_before
        assert not app.queue.list_all()
        # Include the final interval even if warmup finished before the first
        # 50ms heartbeat. An empty sample is not evidence of a UI stall.
        finished = time.monotonic() - started
        gaps = [b - a for a, b in zip([0, *pulses], [*pulses, finished])]
        assert max(gaps) < 2, gaps
        clicked = time.monotonic()
        app._rule_settings()
        callback_time = time.monotonic() - clicked
        assert app._rule_settings_popup is popup and not popup._building
        assert popup.top.attributes("-alpha") == 1
        if sys.platform == "win32":
            assert not popup.top.attributes("-disabled") and not popup.top.attributes("-toolwindow")
        app.update()
        first_paint = time.monotonic() - clicked
        assert popup.top.winfo_ismapped()
        assert popup.save_button.cget("state") == "normal"
        for tab in ("E/M", "THỰC THI", "NGHIỆP VỤ"):
            popup.tabs.set(tab)
        settled = tk.BooleanVar(master=app, value=False)
        app.after(200, lambda: settled.set(True))
        app.wait_variable(settled)
        assert popup.tabs.tab("NGHIỆP VỤ").winfo_ismapped()
        popup._close()
        assert app._rule_preload_after is not None
        app._rule_settings_popup = None
        assert app.settings.to_dict() == settings_before
        assert app.bridge.read_config().to_dict() == runtime_before
        assert not app.queue.list_all() and not callback_errors, callback_errors
        handle = app._rule_preload_after
        app.running = False
        app._cancel_rule_preload()
        assert handle not in app.tk.call("after", "info")
        print("RULE_PRELOAD_OK", os.environ["STARTUP_SMOKE_MODE"], os.environ["RULE_PRELOAD_DPI"],
              "warm_input_gap", round(max(gaps), 4), "click_callback", round(callback_time, 4),
              "first_paint", round(first_paint, 4), flush=True)
'''


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("dpi", ["1.0", "1.5", "2.0"])
def test_automatic_preload_does_not_show_steal_focus_write_settings_or_touch_trading(mode, dpi):
    project = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location("rule_preload_harness", project / "support/tests/ui/test_app_startup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    marker = '        # Native Tk typing must survive periodic AUTO refreshes.'
    cleanup = module.STARTUP_SMOKE[module.STARTUP_SMOKE.rindex('    finally:\n        for popup in popups:'):]
    script = module.STARTUP_SMOKE.split(marker)[0] + PRELOAD_PROBE + cleanup
    script = script.replace('    app = VikingApp(account_id="PAPER")', '''    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker
    ScalingTracker.get_window_dpi_scaling = classmethod(lambda cls, window: float(os.environ["RULE_PRELOAD_DPI"]))
    app = VikingApp(account_id="PAPER")''', 1)
    artifacts = project / ".artifacts/rule_preload_20261012"
    artifacts.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [sys.executable, "-B", "-c", script], cwd=project,
        env={**os.environ, "STARTUP_SMOKE_MODE": mode, "STARTUP_SMOKE_SCALING": "1.0", "RULE_PRELOAD_DPI": dpi},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    (artifacts / f"app_{mode.lower()}_{dpi}.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RULE_PRELOAD_OK" in result.stdout
