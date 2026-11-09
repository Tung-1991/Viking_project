"""Related regression cases; fixtures and assertions are preserved."""
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
import pytest
from support.tests.ui.test_dashboard_order_preview import _Label, _Value
from support.tests.ui.test_demo_order_display import table_subject
from support.tests.ui.test_account_refresh_health import broker, closed_order_dashboard, dashboard
from viking_v2.dashboard.account_money import account_money, account_valuation_quotes, close_quote_from_ohlc, market_display_quote, quote_time_hint
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.models import TradeCycle
from viking_v2.trading.market import VN_TZ
from viking_v2.trading.validation import quote_diagnostics, quote_is_fresh
import os
from pathlib import Path
import subprocess
import sys
from support.tests.ui.test_app_startup import STARTUP_SMOKE


# premarket display price
def at(day, hour, minute=0):
    return datetime(2026, 10, day, hour, minute, tzinfo=VN_TZ).timestamp()


PREOPEN = at(20, 8, 27)
PRIOR_BAR = at(19, 9)
PRIOR_FETCH = at(19, 19, 40)
POSITION = dict(symbol="HDB", openQuantity=200, tradeQuantity=200,
                costPrice=22_750, marketPrice=22_600, price_unit="VND")
BALANCE = {"stock": {"totalCash": 10_000_000, "totalDebt": 0}}


def confirmed_close(*, bar_time=PRIOR_BAR, received_at=PRIOR_FETCH, price=22.75):
    return dict(symbol="HDB", price=price, source="CLOSE", confirmed=True,
                boardId="G1", price_source="MATCH", frozen=True,
                timestamp=bar_time, bar_time=bar_time, received_at=received_at)


def preopen_status():
    old_match = dict(symbol="HDB", price=22.65, source="REST", boardId="G1",
                     price_source="MATCH", timestamp=at(19, 14, 29),
                     received_at=at(19, 14, 29))
    bad = {**old_match, "price": 999, "source": "WS", "price_source": "EXPECTED",
           "stale": True, "frozen": True, "timestamp": PREOPEN, "received_at": PREOPEN}
    return dict(market_status="CLOSED", symbol_phases={"HDB": "CLOSED"},
                ticks={"HDB": bad}, last_valid_ticks={"HDB": old_match})


def display_view(status, close):
    return SimpleNamespace(bridge=SimpleNamespace(read_status=lambda: status),
                           _account_close_quotes={"HDB": close},
                           _current_market_status=status["market_status"],
                           _current_tick=status["ticks"]["HDB"])


@pytest.mark.parametrize("now,bar_time", [
    (PREOPEN, PRIOR_BAR),                  # Tuesday morning, Monday close.
    (at(18, 8, 27), at(16, 9)),           # Sunday morning, Friday close.
    (at(19, 8, 27), at(16, 9)),           # Monday morning, Friday close.
])
def test_ohlc_uses_latest_completed_session_before_the_next_open(now, bar_time):
    quote = close_quote_from_ohlc("HDB", {"s": "ok", "t": [bar_time], "c": [22.75]}, now=now)
    assert quote is not None, "Completed previous DNSE session must not disappear at midnight"
    assert quote["price"] == 22.75 and quote["source"] == "CLOSE"
    assert quote["bar_time"] == bar_time and quote["received_at"] == now
    assert quote.get("frozen") and not quote_is_fresh(quote, "HDB", now=now)


def test_ohlc_ignores_current_premarket_stub_and_does_not_invent_today_close():
    quote = close_quote_from_ohlc("HDB", {
        "s": "ok", "t": [PRIOR_BAR, at(20, 9)], "c": [22.75, 999],
    }, now=PREOPEN)
    assert quote is not None
    assert quote["price"] == 22.75 and quote["bar_time"] == PRIOR_BAR


@pytest.mark.parametrize("changes", [
    {"t": [at(20, 9)], "c": [999]},
    {"t": [at(21, 9)], "c": [999]},
    {"s": "no_data", "t": [PRIOR_BAR], "c": [22.75]},
    {"t": [PRIOR_BAR], "c": [float("nan")]},
])
def test_ohlc_missing_completed_price_stays_missing(changes):
    assert close_quote_from_ohlc("HDB", {"s": "ok", **changes}, now=PREOPEN) is None


@pytest.mark.parametrize("phase", ["CLOSED", "WEEKEND", "HOLIDAY"])
@pytest.mark.parametrize("received_at", [PRIOR_FETCH, PREOPEN])
def test_same_completed_close_survives_midnight_with_original_provenance(received_at, phase):
    status = preopen_status()
    status.update(market_status=phase, symbol_phases={"HDB": phase})
    close = confirmed_close(received_at=received_at)
    before = deepcopy((status, close))
    view = display_view(status, close)
    selected = account_valuation_quotes(status, {"HDB": close}, now=PREOPEN)
    picked = market_display_quote(view, "HDB", status, now=PREOPEN)
    assert picked.get("price") == 22.75
    assert selected["HDB"]["price"] == picked["price"]
    assert picked["source"] == "CLOSE" and picked["bar_time"] == PRIOR_BAR
    assert picked["received_at"] == received_at
    assert "19/10/2026" in quote_time_hint(picked)
    assert not quote_is_fresh(picked, "HDB", now=PREOPEN)
    assert quote_diagnostics(picked, "HDB", now=PREOPEN)["reason"] == "FROZEN"
    assert (status, close) == before
    # Displaying a previous session must not clear the actual execution guard.
    assert not quote_is_fresh(status["ticks"]["HDB"], "HDB", now=PREOPEN)


@pytest.mark.parametrize("bad_changes", [
    {"price_source": "EXPECTED"}, {"boardId": "G4"}, {"stale": True},
    {"health": "REST_UNAVAILABLE"}, {"symbol": "MSN"},
    {"received_at": at(21, 10)}, {"bar_time": at(21, 9), "timestamp": at(21, 9)},
])
def test_cross_day_exception_never_admits_invalid_price(bad_changes):
    status = preopen_status()
    close = {**confirmed_close(received_at=PREOPEN), **bad_changes}
    picked = market_display_quote(display_view(status, close), "HDB", status, now=PREOPEN)
    assert picked.get("price") != 999
    assert picked.get("source") != "CLOSE"
    assert not quote_is_fresh(picked, "HDB", now=PREOPEN)


@pytest.mark.parametrize("phase", ["OPEN", "CONTINUOUS", "ATO", "ATC", "BREAK", "LUNCH"])
def test_new_live_matched_price_supersedes_prior_close_without_mutating_either(phase):
    now = at(20, 10)
    status = preopen_status()
    status.update(market_status=phase, symbol_phases={"HDB": phase})
    status["ticks"]["HDB"] = dict(symbol="HDB", price=22.9, source="WS", boardId="G1",
                                   price_source="MATCH", timestamp=now-1, received_at=now-1)
    close = confirmed_close()
    before = deepcopy((status, close))
    picked = market_display_quote(display_view(status, close), "HDB", status, now=now)
    assert picked["price"] == 22.9 and picked["source"] == "WS"
    assert quote_is_fresh(picked, "HDB", now=now)
    assert (status, close) == before


@pytest.mark.parametrize("phase", ["ATO", "OPEN", "BREAK", "LUNCH"])
def test_today_saved_match_supersedes_prior_close_when_current_tick_is_invalid(phase):
    now = at(20, 12)
    status = preopen_status()
    status.update(market_status=phase, symbol_phases={"HDB": phase})
    status["last_valid_ticks"]["HDB"].update(
        price=22.9, timestamp=at(20, 10), received_at=at(20, 10))
    before = deepcopy(status)
    picked = market_display_quote(display_view(status, confirmed_close()), "HDB", status, now=now)
    assert picked["price"] == 22.9 and picked["source"].startswith("REST_")
    assert picked["timestamp"] == at(20, 10) and picked.get("frozen")
    assert not quote_is_fresh(picked, "HDB", now=now)
    assert status == before


@pytest.mark.parametrize("phase", ["CLOSED", "WEEKEND", "HOLIDAY", "ATO", "OPEN"])
def test_cold_premarket_refresh_loads_previous_dnse_session_with_retry_throttle(closed_order_dashboard, phase):
    view, clock, broker_clock, session = closed_order_dashboard
    now = at(20, 9, 5) if phase in {"ATO", "OPEN"} else PREOPEN
    clock["now"] = broker_clock["now"] = now
    view.symbol = _Value("HDB")
    view.status.update(preopen_status())
    view.status.update(market_status=phase, symbol_phases={"HDB": phase})
    if phase in {"ATO", "OPEN"}:
        view.status.update(ticks={}, last_valid_ticks={})
    calls = []
    def get_ohlc(symbol, resolution, since, until):
        calls.append((symbol, resolution, since, until))
        return {"s": "ok", "t": [PRIOR_BAR], "c": [22.75]}
    view.real.get_ohlc = get_ohlc
    ledger_before = [cycle.to_dict() for cycle in view.trade_state.list_cycles()]
    queue_before = [order.to_dict() for order in view.queue.list_all()]
    view._refresh_snapshots()
    assert calls and calls[0][0:2] == ("HDB", "1D")
    quote = getattr(view, "_account_close_quotes", {}).get("HDB")
    assert quote is not None, "Cold premarket API response must reach the display cache"
    assert quote["price"] == 22.75 and quote["bar_time"] == PRIOR_BAR
    assert quote["received_at"] == now
    clock["now"] += 1
    view._refresh_snapshots()
    assert len(calls) == 1
    assert all(method == "GET" for method, _url in session.calls)
    assert [cycle.to_dict() for cycle in view.trade_state.list_cycles()] == ledger_before
    assert [order.to_dict() for order in view.queue.list_all()] == queue_before


@pytest.mark.parametrize("repeated_receipt", [False, True])
def test_prior_close_fetched_today_never_overrides_new_session_matched_price_after_close(repeated_receipt):
    now = at(20, 16)
    status = preopen_status()
    status["ticks"]["HDB"] = dict(symbol="HDB", price=22.9, source="WS", boardId="G1",
                                   price_source="MATCH", frozen=True,
                                   timestamp=at(20, 14, 45), received_at=at(20, 14, 45))
    if repeated_receipt:
        status["last_valid_ticks"]["HDB"]["received_at"] = now
    close = confirmed_close(received_at=now)
    before = deepcopy((status, close))
    picked = market_display_quote(display_view(status, close), "HDB", status, now=now)
    assert picked["price"] == 22.9
    assert picked["source"] != "CLOSE"
    assert (status, close) == before


def test_completed_today_close_beats_yesterdays_tick_with_newer_receipt_time():
    now = at(20, 16)
    status = preopen_status()
    # A reconnect can receive/repeat an older exchange event after a daily fetch.
    status["last_valid_ticks"]["HDB"]["received_at"] = now
    close = confirmed_close(bar_time=at(20, 9), received_at=now-1, price=22.8)
    picked = market_display_quote(display_view(status, close), "HDB", status, now=now)
    assert picked["price"] == 22.8 and picked["source"] == "CLOSE"


@pytest.mark.parametrize("raw_event", [
    at(20, 10)-1,
    (at(20, 10)-1)*1000,
    (at(20, 10)-1)*1_000_000,
    str(int((at(20, 10)-1)*1000)),
    str(int((at(20, 10)-1)*1_000_000)),
    "2026-10-20T02:59:59Z",
    "2026-10-20T09:59:59+07:00",
    "2026-10-20 09:59:59",
])
@pytest.mark.parametrize("source", ["WS", "REST"])
def test_dnse_event_time_units_and_iso_do_not_hide_valid_new_match_or_break_hint(raw_event, source):
    now = at(20, 10)
    status = preopen_status()
    status.update(market_status="OPEN", symbol_phases={"HDB": "OPEN"})
    status["ticks"]["HDB"] = dict(symbol="HDB", price=22.9, source=source,
                                   boardId="G1", price_source="MATCH", exchange_time=raw_event,
                                   timestamp=now-1, received_at=now-1)
    before = deepcopy(status)
    picked = market_display_quote(display_view(status, confirmed_close()), "HDB", status, now=now)
    assert picked.get("price") == 22.9
    assert picked["source"] == source and quote_is_fresh(picked, "HDB", now=now)
    assert "20/10/2026 09:59:59" in quote_time_hint(picked)
    assert status == before


def test_newer_market_event_beats_saved_tick_that_only_has_a_newer_receipt():
    now = at(20, 16)
    status = preopen_status()
    status["ticks"]["HDB"] = dict(symbol="HDB", price=22.9, source="WS", boardId="G1",
                                   price_source="MATCH", frozen=True,
                                   timestamp=at(20, 14, 45), received_at=at(20, 14, 45),
                                   exchange_time="2026-10-20 14:45:00")
    status["last_valid_ticks"]["HDB"].update(
        timestamp=at(20, 9), exchange_time=int(at(20, 9)*1000), received_at=now)
    picked = market_display_quote(display_view(status, {}), "HDB", status, now=now)
    assert picked["price"] == 22.9
    assert "20/10/2026 14:45:00" in quote_time_hint(picked)


def test_ohlc_sorts_by_completed_event_time_and_skips_configured_holidays():
    payload = {"s": "ok", "t": [PRIOR_BAR, at(16, 9), at(20, 9)],
               "c": [22.75, 22.6, 999]}
    quote = close_quote_from_ohlc("HDB", payload, now=PREOPEN)
    assert quote["price"] == 22.75 and quote["bar_time"] == PRIOR_BAR
    quote = close_quote_from_ohlc("HDB", payload, now=PREOPEN, holidays=["2026-10-19"])
    assert quote["price"] == 22.6 and quote["bar_time"] == at(16, 9)


def test_ohlc_can_show_last_completed_session_after_a_long_holiday_but_not_unbounded_history():
    old = datetime(2026, 9, 29, 9, tzinfo=VN_TZ).timestamp()
    quote = close_quote_from_ohlc("HDB", {"t": [old], "c": [22.75]}, now=PREOPEN)
    assert quote is not None and quote["bar_time"] == old
    ancient = datetime(2026, 9, 18, 9, tzinfo=VN_TZ).timestamp()
    assert close_quote_from_ohlc("HDB", {"t": [ancient], "c": [22.75]}, now=PREOPEN) is None


@pytest.mark.parametrize("phase", ["CLOSED", "WEEKEND", "HOLIDAY"])
def test_failed_daily_api_keeps_saved_matched_price_for_off_session_display_only(phase):
    status = preopen_status()
    status.update(market_status=phase, symbol_phases={"HDB": phase})
    before = deepcopy(status)
    picked = market_display_quote(display_view(status, {}), "HDB", status, now=PREOPEN)
    assert picked["price"] == 22.65 and picked["source"] == "REST_LAST"
    assert picked["timestamp"] == status["last_valid_ticks"]["HDB"]["timestamp"]
    assert picked["received_at"] == status["last_valid_ticks"]["HDB"]["received_at"]
    assert picked.get("frozen") and not quote_is_fresh(picked, "HDB", now=PREOPEN)
    assert status == before


@pytest.mark.parametrize("phase", ["OPEN", "CONTINUOUS", "ATO", "ATC", "BREAK", "LUNCH"])
def test_prior_close_stays_visible_until_the_first_new_match_but_never_authorizes_execution(phase):
    now = at(20, 12)
    status = preopen_status()
    status.update(market_status=phase, symbol_phases={"HDB": phase})
    picked = market_display_quote(display_view(status, confirmed_close()), "HDB", status, now=now)
    assert picked.get("source") == "CLOSE" and picked["price"] == 22.75
    assert picked.get("frozen")
    assert not quote_is_fresh(picked, "HDB", now=now)
    assert picked["bar_time"] == PRIOR_BAR and picked["received_at"] == PRIOR_FETCH
    assert "19/10/2026" in quote_time_hint(picked)


@pytest.mark.parametrize("phase", ["ATO", "OPEN"])
def test_active_session_does_not_poll_daily_history_when_today_match_is_visible(closed_order_dashboard, phase):
    view, clock, broker_clock, _session = closed_order_dashboard
    now = at(20, 9, 5)
    clock["now"] = broker_clock["now"] = now
    view.symbol = _Value("HDB")
    view.status.update(market_status=phase, symbol_phases={"HDB": phase}, ticks={"HDB": {
        "symbol": "HDB", "price": 22.9, "source": "WS", "boardId": "G1",
        "price_source": "MATCH", "timestamp": now-1, "received_at": now-1,
    }}, last_valid_ticks={})
    view._account_close_quotes = {"HDB": confirmed_close()}
    calls = []
    def get_ohlc(*args):
        calls.append(args)
        return {"t": [PRIOR_BAR], "c": [22.75]}
    view.real.get_ohlc = get_ohlc
    view._refresh_snapshots()
    assert calls == []
    picked = market_display_quote(view, "HDB", view.status, now=now)
    assert picked["price"] == 22.9 and picked["source"] == "WS"


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_premarket_market_pnl_nav_and_fee_use_the_same_previous_close(ui_root, monkeypatch, mode):
    import viking_v2.dashboard.actions as actions
    import viking_v2.dashboard.tables as tables

    monkeypatch.setattr(actions.time, "time", lambda: PREOPEN)
    monkeypatch.setattr(tables.time, "time", lambda: PREOPEN)
    status = preopen_status()
    cycle = TradeCycle("PREOPEN-" + mode, "HDB", execution_mode=mode)
    cycle.record_buy_fill(200, 22.75, fee=5_460)
    row = {**POSITION, "tradeId": cycle.id}
    view, tree = table_subject(ui_root, mode, positions=[row], cycles=[cycle])
    view.symbol, view.mode = _Value("HDB"), _Value(mode)
    view.order_type, view.price = _Value("MARKET"), _Value("")
    view.bridge = SimpleNamespace(read_status=lambda: status)
    view._account_close_quotes = {"HDB": confirmed_close()}
    view._current_tick = status["ticks"]["HDB"]
    view._current_tick_price, view._current_market_status = 999, "CLOSED"
    view.lbl_price, view.lbl_change, view.lbl_market = _Label(), _Label(), _Label()
    before = deepcopy((status, row, cycle.to_dict()))
    try:
        DashboardActionsMixin._refresh_main_quote_display(view)
        view._render_tables(status)
        iid, = tree.get_children()
        pnl = tree.set(iid, "PnL_MAE_MFE")
        pnl_hint = tree._viking_row_hints[iid]["PnL_MAE_MFE"]
        fee_hint = tree._viking_row_hints[iid]["CostInfo"]
        assert view.lbl_price.options["text"] == "22,750"
        assert "TRƯỚC PHÍ" in pnl and "0đ" in pnl
        assert "Giá 22,750" in pnl_hint and "CLOSE" in pnl_hint
        assert "200 CP × 22,750" in fee_hint
        selected = account_valuation_quotes(status, view._account_close_quotes, now=PREOPEN)
        summary = account_money(BALANCE, [row], selected, now=PREOPEN)
        assert summary["stock_value"] == 4_550_000
        assert summary["valuation_rows"][0]["source"] == "CLOSE"
        assert (status, row, cycle.to_dict()) == before
        assert view.queue.list_all() == []
    finally:
        tree.destroy()


# premarket startup
PREOPEN_PROBE = r'''
        from copy import deepcopy
        from datetime import datetime
        from unittest.mock import patch
        from viking_v2.dashboard.account_money import close_quote_from_ohlc
        from viking_v2.trading.market import VN_TZ
        from viking_v2.trading.validation import quote_is_fresh

        stamp = lambda day, hour, minute=0: datetime(2026, 10, day, hour, minute, tzinfo=VN_TZ).timestamp()
        now = stamp(20, 8, 27)
        app.symbol.set("HDB")
        app.order_type.set("MARKET")
        app.quantity.delete(0, tk.END)
        app.quantity.insert(0, "200")
        app._cached_fee_rate = lambda *_a: .0012
        app._preview_entry_checks = lambda *_a, **_kw: {
            "order_budget": 7_500_000, "available_cash": 50_000_000, "nav": 50_000_000,
        }
        app.snapshots = {book: ({"equity": 50_000_000, "availableCash": 50_000_000}, [], [])
                         for book in ("REAL", "PAPER")}
        raw = {"symbol": "HDB", "price": 999, "price_source": "EXPECTED",
               "source": "WS", "stale": True, "frozen": True, "timestamp": now}
        status = {"market_status": "CLOSED", "symbol_phases": {"HDB": "CLOSED"},
                  "ticks": {"HDB": raw}}
        app.bridge.read_status = lambda: status
        app._current_tick = dict(raw)
        app._current_tick_price, app._current_market_status = 999, "CLOSED"
        # Synthetic daily input reproduces the actual 19/10 DNSE HDB close.
        close = close_quote_from_ohlc("HDB", {"t": [stamp(19, 9)], "c": [22.75]}, now=stamp(19, 19, 40))
        app._account_close_quotes = {"HDB": close}
        before = deepcopy((status, close, app.settings.to_dict(), app.bridge.read_config().to_dict()))
        with patch("time.time", return_value=now):
            app._update_order_preview()
            app.update_idletasks()
            for label in (app.lbl_price, app.preview_live_value, app.preview_entry_value):
                assert label.cget("text") == "22,750", label.cget("text")
            for label in (app.lbl_tp_preview, app.lbl_sl_preview, app.preview_tp_value, app.preview_sl_value):
                assert label.cget("text") not in {"", "--", "---", "NA", "—"}, label.cget("text")
            assert "19/10/2026" in app._quote_health_hint()
            assert "CLOSE" in app._quote_health_hint()
            assert not quote_is_fresh(app._display_market_quote, "HDB", now=now)
            assert not quote_is_fresh(app._shared_tick("HDB"), "HDB", now=now)
            # A new matched observation takes over all three native price cells.
            status["market_status"] = status["symbol_phases"]["HDB"] = "OPEN"
            status["ticks"]["HDB"] = {"symbol": "HDB", "price": 22.9, "source": "WS",
                "boardId": "G1", "price_source": "MATCH", "timestamp": now - 1}
            app._current_tick = dict(status["ticks"]["HDB"])
            app._current_tick_price, app._current_market_status = 22.9, "OPEN"
            app._update_order_preview()
            for label in (app.lbl_price, app.preview_live_value, app.preview_entry_value):
                assert label.cget("text") == "22,900", label.cget("text")
        assert close == before[1]
        assert app.settings.to_dict() == before[2]
        assert app.bridge.read_config().to_dict() == before[3]
        assert not callback_errors, callback_errors
        assert not app.queue.list_all() and not app.bridge.read_config().bot_enabled
        print("PREMARKET_UI_OK", app.mode.get(), flush=True)
'''


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("scaling", ["1.0", "1.5"])
def test_native_preopen_price_and_preview_survive_overnight(mode, scaling):
    project = Path(__file__).resolve().parents[3]
    marker = "        # Native Tk typing must survive periodic AUTO refreshes."
    cleanup = STARTUP_SMOKE[STARTUP_SMOKE.rindex("    finally:\n        for popup in popups:"):]
    # Import mock before the startup harness replaces subprocess.Popen; asyncio
    # subclasses Popen during import on Windows.
    script = "from unittest.mock import patch\n" + STARTUP_SMOKE.split(marker)[0] + PREOPEN_PROBE + cleanup
    result = subprocess.run(
        [sys.executable, "-B", "-c", script], cwd=project,
        env={**os.environ, "STARTUP_SMOKE_MODE": mode, "STARTUP_SMOKE_SCALING": scaling},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PREMARKET_UI_OK" in result.stdout
