"""Related regression cases; fixtures and assertions are preserved."""
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
import pytest
from viking_v2.dashboard.quote_direction import QuoteDirection, TICK_DOWN_BG, TICK_UP_BG, quote_background
from viking_v2.dashboard.view import COL_PREVIEW_TEXT, COL_RED, COL_SURFACE_2
from viking_v2.trading.market import VN_TZ
import os
from pathlib import Path
import subprocess
import sys
from support.tests.ui.test_app_startup import STARTUP_SMOKE


# quote direction
START = datetime(2026, 10, 12, 14, 0, tzinfo=VN_TZ).timestamp()


def tick(stamp, symbol="HDB", **changes):
    return {"symbol": symbol, "source": "WS", "timestamp": stamp, **changes}


def observe(state, price, index=0, symbol="HDB", **changes):
    now = START + index
    return state.observe(symbol, price, tick(now, symbol, **changes), "OPEN", now=now)


def test_up_down_equal_keep_latest_direction_and_do_not_mutate_tick():
    state = QuoteDirection()
    assert observe(state, 22.3) == COL_SURFACE_2
    assert observe(state, 22.4, 1) == TICK_UP_BG
    assert observe(state, 22.35, 2) == TICK_DOWN_BG
    assert observe(state, 22.35, 3) == TICK_DOWN_BG
    assert observe(state, 22.35, 4) == TICK_DOWN_BG
    assert observe(state, 22.4, 5) == TICK_UP_BG
    source = tick(START + 5)
    before = deepcopy(source)
    assert state.observe("HDB", 22.4, source, "OPEN", now=START + 5) == TICK_UP_BG
    assert source == before


@pytest.mark.parametrize("changes", [
    {"stale": True}, {"frozen": True}, {"price_frozen": True}, {"health": "REST_UNAVAILABLE"},
    {"source": "CLOSE"}, {"symbol": "MSN"}, {"timestamp": 0}, {"timestamp": float("nan")},
    {"timestamp": START - 11}, {"timestamp": START + 20},
])
def test_invalid_or_old_data_resets_and_next_valid_quote_starts_neutral(changes):
    state = QuoteDirection()
    observe(state, 22.3)
    assert observe(state, 22.4, 1) == TICK_UP_BG
    assert state.observe("HDB", 22.5, tick(START + 2, **changes), "OPEN", now=START + 2) == COL_SURFACE_2
    assert observe(state, 22.6, 3) == COL_SURFACE_2


@pytest.mark.parametrize("phase", ["LUNCH", "CLOSED", "HOLIDAY", "CALENDAR_UNKNOWN"])
def test_outside_session_resets_old_direction(phase):
    state = QuoteDirection()
    observe(state, 22.3)
    observe(state, 22.4, 1)
    assert state.observe("HDB", 22.4, tick(START + 2), phase, now=START + 2) == COL_SURFACE_2
    assert observe(state, 22.5, 3) == COL_SURFACE_2


@pytest.mark.parametrize("price", [0, -1, float("nan"), float("inf"), None])
def test_bad_prices_clear_background(price):
    state = QuoteDirection()
    observe(state, 22.3)
    observe(state, 22.4, 1)
    assert observe(state, price, 2) == COL_SURFACE_2


def test_symbol_day_and_display_rounding_do_not_create_false_moves():
    state = QuoteDirection()
    observe(state, 22.3)
    observe(state, 22.4, 1)
    assert observe(state, 40, 2, "MSN") == COL_SURFACE_2
    assert observe(state, 40.00001, 3, "MSN") == COL_SURFACE_2
    assert observe(state, 40.001, 4, "MSN") == TICK_UP_BG
    tomorrow = START + timedelta(days=1).total_seconds()
    assert state.observe("MSN", 41, tick(tomorrow, "MSN"), "OPEN", now=tomorrow) == COL_SURFACE_2


def test_older_redraw_does_not_overwrite_last_observation():
    state = QuoteDirection()
    observe(state, 22.3)
    observe(state, 22.4, 2)
    assert state.observe("HDB", 22.2, tick(START + 1), "OPEN", now=START + 3) == COL_SURFACE_2
    assert observe(state, 22.35, 4) == TICK_DOWN_BG


def test_labels_keep_independent_observations_without_new_timers():
    subject = SimpleNamespace()
    for cell in ("main", "preview"):
        assert quote_background(subject, cell, "HDB", 22.3, tick(START), "OPEN", now=START) == COL_SURFACE_2
        assert quote_background(subject, cell, "HDB", 22.4, tick(START + 1), "OPEN", now=START + 1) == TICK_UP_BG
    assert set(subject.__dict__) == {"_quote_direction_states"}


def test_main_quote_keeps_reference_colour_and_limit_price_inputs(monkeypatch):
    from support.tests.ui.test_dashboard_order_preview import _main_quote_subject
    import viking_v2.dashboard.actions as actions
    import viking_v2.dashboard.quote_direction as colors
    subject = _main_quote_subject("MARKET")
    subject.symbol.value = "HDB"
    subject._current_market_status = "OPEN"
    clock = [START]
    monkeypatch.setattr(actions.time, "time", lambda: clock[0])
    monkeypatch.setattr(colors.time, "time", lambda: clock[0])
    for index, (price, background, text_color) in enumerate([
        (22.3, COL_SURFACE_2, COL_RED), (22.4, TICK_UP_BG, COL_RED),
        (22.35, TICK_DOWN_BG, COL_RED), (22.35, TICK_DOWN_BG, COL_RED),
        (22.5, TICK_UP_BG, COL_PREVIEW_TEXT),
    ]):
        clock[0] = START + index
        subject._current_tick = tick(clock[0], price=price, reference=22.5)
        subject._current_tick_price = price
        subject._refresh_main_quote_display()
        assert subject.lbl_price.options["fg_color"] == background
        assert subject.lbl_price.options["text_color"] == text_color
    subject.order_type.value = "LO"
    subject.price.value = "22,200"
    subject._refresh_main_quote_display()
    assert subject.lbl_price.options["text"] == "22,200"
    assert subject.lbl_price.options["fg_color"] == COL_SURFACE_2
    assert subject.price.value == "22,200"


# quote direction startup
QUOTE_PROBE = r'''
        from copy import deepcopy
        from viking_v2.dashboard.quote_direction import TICK_UP_BG, TICK_DOWN_BG
        from viking_v2.dashboard.view import COL_SURFACE_2, COL_RED, COL_WARN
        app.update()
        before_settings = app.settings.to_dict()
        before_runtime = app.bridge.read_config().to_dict()
        app._preview_entry_checks = lambda *_a, **_kw: {
            "order_budget": 7_500_000, "available_cash": 50_000_000, "nav": 50_000_000,
        }
        app._cached_fee_rate = lambda *_a: .0012
        app.snapshots = {mode: ({"equity": 50_000_000, "availableCash": 50_000_000}, [], [])
                         for mode in ("REAL", "PAPER")}
        app.symbol.set("HDB")
        app.order_type.set("MARKET")
        app.quantity.delete(0, tk.END)
        app.quantity.insert(0, "100")
        source = {}
        app.bridge.read_status = lambda: source
        for price, background in ((22.3, COL_SURFACE_2), (22.4, TICK_UP_BG),
                                  (22.35, TICK_DOWN_BG), (22.35, TICK_DOWN_BG)):
            quote = {"symbol": "HDB", "price": price, "reference": 22.5, "ceiling_price": 24,
                     "timestamp": time.time(), "source": "WS"}
            source = {"market_status": "OPEN", "ticks": {"HDB": quote}}
            original = deepcopy(source)
            app._current_tick = dict(quote)
            app._current_tick_price = price
            app._current_market_status = "OPEN"
            app._update_order_preview()
            app._refresh_full_order_preview(source)
            app.update()
            for label in (app.lbl_price, app.preview_live_value):
                assert label.cget("fg_color") == background, label.cget("fg_color")
                assert label.cget("text") == f"{price * 1000:,.0f}"
            assert app.lbl_price.cget("text_color") == COL_RED  # still below reference
            assert source == original
        for phase, changes in (("LUNCH", {}), ("OPEN", {"timestamp": time.time() - 30})):
            quote = {**quote, **changes}
            source = {"market_status": phase, "ticks": {"HDB": quote}}
            # Retain a previously verified matched sample for display when
            # the new live observation becomes stale; never repair its flags.
            if changes:
                source["last_valid_ticks"] = {"HDB": {**quote, "stale": False}}
            app._current_tick = dict(quote)
            app._current_market_status = phase
            app._update_order_preview()
            app._refresh_full_order_preview(source)
            for label in (app.lbl_price, app.preview_live_value):
                assert label.cget("fg_color") == COL_SURFACE_2
                assert label.cget("text_color") == COL_WARN
        assert app.settings.to_dict() == before_settings
        assert app.bridge.read_config().to_dict() == before_runtime
        assert app.quantity.get() == "100" and not app.queue.list_all()
        assert not callback_errors, callback_errors
        print("QUOTE_DIRECTION_OK", os.environ["STARTUP_SMOKE_MODE"], os.environ["STARTUP_SMOKE_SCALING"], flush=True)
'''


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("scaling", ["1.0", "1.5"])
def test_native_price_backgrounds_preserve_settings_queue_and_order_inputs(mode, scaling):
    project = Path(__file__).resolve().parents[3]
    marker = '        # Native Tk typing must survive periodic AUTO refreshes.'
    cleanup = STARTUP_SMOKE[STARTUP_SMOKE.rindex('    finally:\n        for popup in popups:'):]
    script = STARTUP_SMOKE.split(marker)[0] + QUOTE_PROBE + cleanup
    result = subprocess.run(
        [sys.executable, "-B", "-c", script], cwd=project,
        env={**os.environ, "STARTUP_SMOKE_MODE": mode, "STARTUP_SMOKE_SCALING": scaling},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    artifacts = project / ".artifacts/quote_direction_20261012"
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / f"native_{mode.lower()}_{scaling}.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "QUOTE_DIRECTION_OK" in result.stdout
