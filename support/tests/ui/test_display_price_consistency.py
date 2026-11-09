"""P1C-6: one read-only matched mark for MARKET, holding PnL and NAV.

Synthetic inputs reproduce the observed MSN provenance, without reading an
account, requesting a quote, or sending an order.
"""
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pytest

from support.tests.ui.test_dashboard_order_preview import _Label, _Value
from support.tests.ui.test_demo_order_display import table_subject
from viking_v2.dashboard.account_money import (
    account_money, account_valuation_quotes, close_quote_from_ohlc,
    market_display_quote, quote_time_hint,
)
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.position_value import position_mark
from viking_v2.models import TradeCycle
from viking_v2.trading.market import VN_TZ
from viking_v2.trading.validation import quote_is_fresh


def stamp(hour, minute, second=0, *, day=19):
    return datetime(2026, 10, day, hour, minute, second, tzinfo=VN_TZ).timestamp()


NOW = stamp(16, 0)
BALANCE = {"stock": {"totalCash": 10_000_000, "totalDebt": 0}}
POSITION = dict(symbol="MSN", openQuantity=200, tradeQuantity=200,
                costPrice=70_900, marketPrice=72_200, price_unit="VND")


def matched(price=72.2, observed=None, **changes):
    observed = stamp(14, 42, 49) if observed is None else observed
    return dict(symbol="MSN", price=price, source="REST", boardId="G1",
                price_source="MATCH", timestamp=observed, received_at=observed,
                exchange_time="2026-10-19T07:29:59Z", **changes)


def observed_status(phase="CLOSED"):
    # The newer *receipt* is an indicative observation, not a matched trade.
    expected = {**matched(72.4, stamp(14, 44, 58)), "source": "WS",
                "price_source": "EXPECTED", "stale": True, "frozen": True}
    return dict(market_status=phase, symbol_phases={"MSN": phase},
                ticks={"MSN": expected}, last_valid_ticks={"MSN": matched()})


def display_view(status, closes=None):
    return SimpleNamespace(bridge=SimpleNamespace(read_status=lambda: status),
                           _account_close_quotes=closes or {},
                           _current_market_status=status["market_status"],
                           _current_tick=status.get("ticks", {}).get("MSN", {}))


def final_close():
    return close_quote_from_ohlc("MSN", {"t": [stamp(9, 0)], "c": [72.4]}, now=NOW)


def test_actual_msn_indicative_receipt_cannot_replace_known_matched_mark():
    status = observed_status()
    before = deepcopy(status)
    view = display_view(status)
    picked = market_display_quote(view, "MSN", now=NOW)
    selected = account_valuation_quotes(status, now=NOW)
    price, source = position_mark("MSN", POSITION, selected.get("MSN"), {}, now=NOW)
    nav = account_money(BALANCE, [POSITION], selected, now=NOW)
    assert picked["price"] == price == 72.2
    assert source == picked["source"] == "REST_LAST"
    assert nav["stock_value"] == 14_440_000
    assert not quote_is_fresh(picked, "MSN", now=NOW)
    assert status == before  # Display cannot repair or authorize a trading tick.


@pytest.mark.parametrize("phase", ["OPEN", "BREAK", "LUNCH", "CLOSED"])
def test_newer_healthy_matched_price_beats_saved_mark_in_every_session_phase(phase):
    status = observed_status(phase)
    status["ticks"]["MSN"] = {**matched(72.4, NOW - 1), "source": "WS"}
    selected = account_valuation_quotes(status, now=NOW)
    picked = market_display_quote(display_view(status), "MSN", status=status, now=NOW)
    price, _source = position_mark("MSN", POSITION, selected.get("MSN"), {}, now=NOW)
    assert picked["price"] == price == 72.4
    assert account_money(BALANCE, [POSITION], selected, now=NOW)["stock_value"] == pytest.approx(14_480_000)


@pytest.mark.parametrize("changes", [
    {"boardId": "G4"}, {"price_source": "EXPECTED"}, {"symbol": "HDB"},
    {"health": "REST_UNAVAILABLE"}, {"stale": True},
    {"timestamp": 0, "received_at": 0},
    {"timestamp": NOW + 60, "received_at": NOW + 60},
    {"timestamp": stamp(14, 42, day=16), "received_at": stamp(14, 42, day=16)},
    {"price": float("nan")}, {"price": float("inf")}, {"price": 0},
])
def test_invalid_frozen_observation_is_never_a_nav_or_pnl_mark(changes):
    bad = {**matched(999), "frozen": True, **changes}
    status = {"market_status": "CLOSED", "ticks": {"MSN": bad},
              "last_valid_ticks": {"MSN": bad}}
    selected = account_valuation_quotes(status, now=NOW)
    nav = account_money(BALANCE, [POSITION], selected, now=NOW)
    price, _source = position_mark("MSN", POSITION, selected.get("MSN"), {}, now=NOW)
    assert nav["stock_value"] == 14_440_000
    assert price == 72.2
    assert not nav["quote_symbols"]


def test_confirmed_close_replaces_intraday_last_but_retains_daily_bar_provenance():
    status = observed_status()
    close = final_close()
    assert close and close["source"] == "CLOSE"
    assert close.get("confirmed") is True
    assert close.get("bar_time") == stamp(9, 0)
    assert close["timestamp"] == stamp(9, 0)
    assert close["received_at"] == NOW  # Fetch time is distinct from the daily bar's open.
    view = display_view(status, {"MSN": close})
    picked = market_display_quote(view, "MSN", status=status, now=NOW)
    selected = account_valuation_quotes(status, view._account_close_quotes, now=NOW)
    assert picked["price"] == selected["MSN"]["price"] == 72.4
    assert picked["source"] == "CLOSE"
    assert not quote_is_fresh(picked, "MSN", now=NOW)
    assert status["ticks"]["MSN"]["price_source"] == "EXPECTED"


@pytest.mark.parametrize("phase", ["OPEN", "BREAK", "LUNCH"])
def test_final_close_cache_does_not_override_current_matching_session(phase):
    status = observed_status(phase)
    status["ticks"]["MSN"] = {**matched(72.3, NOW - 1), "source": "WS"}
    selected = account_valuation_quotes(status, {"MSN": final_close()}, now=NOW)
    assert selected["MSN"]["price"] == 72.3


def test_source_hint_distinguishes_exchange_event_receipt_and_daily_bar():
    selected = account_valuation_quotes(observed_status(), now=NOW)["MSN"]
    hint = quote_time_hint(selected)
    assert "REST_LAST" in hint and "14:42:49" in hint and "14:29:59" in hint
    close_hint = quote_time_hint(final_close())
    assert "CLOSE" in close_hint and "19/10" in close_hint and "16:00:00" in close_hint


@pytest.mark.parametrize("raw", [0, -1, float("nan"), float("inf")])
def test_daily_close_rejects_invalid_price(raw):
    assert close_quote_from_ohlc("MSN", {"t": [stamp(9, 0)], "c": [raw]}, now=NOW) is None


def test_daily_close_is_not_confirmed_before_exchange_close_or_without_data():
    payload = {"t": [stamp(9, 0)], "c": [72.4]}
    assert close_quote_from_ohlc("MSN", payload, now=stamp(14, 0)) is None
    assert close_quote_from_ohlc("MSN", {**payload, "s": "no_data"}, now=NOW) is None


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("after_fees", [False, True])
def test_market_left_holding_pnl_nav_and_sale_estimate_share_the_same_mark(
        ui_root, monkeypatch, mode, after_fees):
    import viking_v2.dashboard.actions as actions
    import viking_v2.dashboard.tables as tables

    monkeypatch.setattr(actions.time, "time", lambda: NOW)
    monkeypatch.setattr(tables.time, "time", lambda: NOW)
    status = observed_status()
    cycle = TradeCycle("P1C-6-" + mode, "MSN", execution_mode=mode)
    cycle.record_buy_fill(200, 70.9, fee=6_381)
    row = {**POSITION, "tradeId": cycle.id}
    if after_fees:
        row["breakEvenPrice"] = 71_000
    view, tree = table_subject(ui_root, mode, positions=[row], cycles=[cycle])
    view.symbol, view.mode = _Value("MSN"), _Value(mode)
    view.order_type, view.price = _Value("MARKET"), _Value("")
    view.bridge = SimpleNamespace(read_status=lambda: status)
    view._account_close_quotes = {}
    view._current_tick = status["ticks"]["MSN"]
    view._current_tick_price, view._current_market_status = 72.4, "CLOSED"
    view.lbl_price, view.lbl_change, view.lbl_market = _Label(), _Label(), _Label()
    before = deepcopy((status, row, cycle.to_dict()))
    try:
        for close, display, gross, net, stock in [
            (None, "72,200", "+260,000đ", "+240,000đ", 14_440_000),
            (final_close(), "72,400", "+300,000đ", "+280,000đ", 14_480_000),
        ]:
            if close:
                view._account_close_quotes["MSN"] = close
            DashboardActionsMixin._refresh_main_quote_display(view)
            view._render_tables(status)
            iid, = tree.get_children()
            text = tree.set(iid, "PnL_MAE_MFE")
            hint = tree._viking_row_hints[iid]["PnL_MAE_MFE"]
            sale_hint = tree._viking_row_hints[iid]["CostInfo"]
            assert view.lbl_price.options["text"] == display
            assert (net if after_fees else gross) in text
            assert ("SAU PHÍ" if after_fees else "TRƯỚC PHÍ") in text
            assert f"Giá {display}" in hint
            assert f"200 CP × {display}" in sale_hint
            assert ("CLOSE" if close else "REST_LAST") in hint
            selected = account_valuation_quotes(status, view._account_close_quotes, now=NOW)
            assert account_money(BALANCE, [row], selected, now=NOW)["stock_value"] == pytest.approx(stock)
        assert (status, row, cycle.to_dict()) == before
        assert view.queue.list_all() == []
    finally:
        tree.destroy()
