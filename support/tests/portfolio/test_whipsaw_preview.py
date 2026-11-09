"""Daily WHIPSAW display stays available without granting a stale BUY."""
from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from support.tests.ui.test_rule_capital_preview import subject, Label
from viking_v2.rules.business import StaticRule, StaticRuleParameters, indicator_snapshot
from viking_v2.trading.market import VN_TZ, merge_tick_into_daily_bars


NOW = datetime(2026, 10, 22, 9, 4, tzinfo=VN_TZ)


def daily_rows():
    prices = [100.] * 260 + [105, 106, 104, 99, 98, 107, 108]
    dates, day = [], NOW.date() - timedelta(days=1)
    while len(dates) < len(prices):
        if day.weekday() < 5:
            dates.append(day)
        day -= timedelta(days=1)
    return [dict(time=int(datetime.combine(day, datetime.min.time(), VN_TZ).timestamp()),
                 open=price, high=price + 1, low=price - 1, close=price, closed=True)
            for day, price in zip(reversed(dates), prices)]


def view_at(monkeypatch, mode):
    monkeypatch.setattr("time.time", lambda: NOW.timestamp())
    monkeypatch.setattr("viking_v2.dashboard.panels.market_now", lambda: NOW)
    view = subject(mode)
    view.rule_state.session_cross = lambda *_args: {}
    for name in ("market", "market_detail", "title", "ema", "sell_ema", "rsi",
                 "phase3", "phase3_detail", "phase3_guard", "reason"):
        setattr(view, f"preview_rule_{name}", Label())
    view._em_states = {}
    view._render_exit_sell_preview = lambda *_args: None
    view._preview_bars_symbol, view._preview_bars = "AAA", daily_rows()
    return view


def old_status(mode, phase):
    marks = indicator_snapshot(daily_rows())
    marks.update(indicator_price=108, indicator_observed_at=NOW.timestamp() - 120)
    return dict(bot_enabled=False, market_status=phase, symbol_phases={"AAA": phase},
        decisions_by_mode={mode: {"AAA": dict(symbol="AAA", action="BUY", signal="BUY",
            details=dict(execution_mode=mode, updated_at=NOW.timestamp() - 120,
                         indicators=marks, entry_checks=dict(whipsaw_crossovers=99)))},
            "PAPER" if mode == "REAL" else "REAL": {"AAA": dict(action="BUY",
                details=dict(entry_checks=dict(whipsaw_crossovers=88)))}},
        ticks={"AAA": dict(symbol="AAA", price=108, timestamp=NOW.timestamp() - 120,
                           stale=True)})


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("phase", ["CLOSED", "ATO", "OPEN"])
def test_daily_whipsaw_remains_visible_when_previous_decision_expires(monkeypatch, mode, phase):
    view = view_at(monkeypatch, mode)
    status = old_status(mode, phase)
    before = deepcopy((status, view._preview_bars, view.settings.to_dict()))
    expected = StaticRule().evaluate({"symbol": "AAA", "bars": daily_rows()}, {}).details["entry_checks"]["whipsaw_crossovers"]
    assert expected == 2
    view._refresh_rule_preview(status, "AAA")
    text = view.preview_rule_phase3_detail.options["text"]
    assert f"WHIPSAW: {expected}/3" in text
    assert "NẾN ĐÓNG" in text
    assert "21/10/2026" in view._whipsaw_preview_hint()
    assert "tham khảo" in view._whipsaw_preview_hint().lower()
    assert not view._preview_rule_decision
    assert (status, view._preview_bars, view.settings.to_dict()) == before


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_whipsaw_fallback_uses_fresh_quote_but_never_revives_old_buy(monkeypatch, mode):
    view = view_at(monkeypatch, mode)
    status = old_status(mode, "OPEN")
    status["ticks"]["AAA"] = dict(symbol="AAA", price=97, timestamp=NOW.timestamp())
    working = merge_tick_into_daily_bars(daily_rows(), status["ticks"]["AAA"])
    expected = StaticRule().evaluate({"symbol": "AAA", "bars": working, "signal_mode": "REALTIME"}, {}).details["entry_checks"]["whipsaw_crossovers"]
    assert expected == 3
    view._refresh_rule_preview(status, "AAA")
    assert "WHIPSAW: 3/3" in view.preview_rule_phase3_detail.options["text"]
    assert "KHÓA BUY" in view.preview_rule_phase3_detail.options["text"]
    assert not view._preview_rule_decision


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_fresh_daemon_decision_replaces_reference_count_and_source(monkeypatch, mode):
    view = view_at(monkeypatch, mode)
    status = old_status(mode, "ATO")
    view._refresh_rule_preview(status, "AAA")
    assert "NẾN ĐÓNG" in view.preview_rule_phase3_detail.options["text"]
    marks = indicator_snapshot(daily_rows())
    marks.update(indicator_price=108, indicator_observed_at=NOW.timestamp())
    latest = dict(symbol="AAA", action="WAIT", reason="HOLD_POSITION", details=dict(
        execution_mode=mode, updated_at=NOW.timestamp(), indicators=marks,
        entry_checks=dict(whipsaw_crossovers=2, whipsaw_limit=3, whipsaw_window=7)))
    status["decisions_by_mode"][mode]["AAA"] = latest
    view._refresh_rule_preview(status, "AAA")
    assert view.preview_rule_phase3_detail.options["text"].endswith(" · OK")
    assert view._preview_whipsaw_evidence == {}
    assert view._preview_rule_decision == latest


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_whipsaw_fallback_never_invents_zero_from_missing_or_short_history(monkeypatch, mode):
    view = view_at(monkeypatch, mode)
    for rows in ([], daily_rows()[-3:]):
        view._preview_bars = rows
        view._refresh_rule_preview(old_status(mode, "ATO"), "AAA")
        assert "WHIPSAW: --/3" in view.preview_rule_phase3_detail.options["text"]
        assert "THIẾU NẾN" in view.preview_rule_phase3_detail.options["text"]
    view._preview_bars, view._preview_bars_symbol = daily_rows(), "OTHER"
    view._refresh_rule_preview(old_status(mode, "ATO"), "AAA")
    assert "WHIPSAW: --/3" in view.preview_rule_phase3_detail.options["text"]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("change", ["PAIR", "WINDOW"])
def test_old_configuration_count_is_not_used_after_pair_or_window_changes(monkeypatch, mode, change):
    view = view_at(monkeypatch, mode)
    status = old_status(mode, "ATO")
    old = status["decisions_by_mode"][mode]["AAA"]
    old["details"]["updated_at"] = NOW.timestamp()
    old["details"]["entry_checks"]["whipsaw_window"] = 7
    if change == "PAIR":
        old["details"]["indicators"]["buy_ema_fast_period"] = 9
    else:
        view.settings.rule_parameters.update(whipsaw_x=3, whipsaw_n=5)
    before = deepcopy(status)
    params = StaticRuleParameters.from_dict(view.settings.rule_parameters)
    expected = StaticRule(params).evaluate({"symbol": "AAA", "bars": daily_rows()}, {}).details["entry_checks"]["whipsaw_crossovers"]
    view._refresh_rule_preview(status, "AAA")
    assert f"WHIPSAW: {expected}/{params.whipsaw_n}" in view.preview_rule_phase3_detail.options["text"]
    assert f"{params.whipsaw_x} phiên" in view.preview_rule_phase3_detail.options["text"]
    assert "NẾN ĐÓNG" in view.preview_rule_phase3_detail.options["text"]
    assert status == before


@pytest.mark.parametrize("fault", [dict(price_source="EXPECTED"), dict(boardId="G4"),
                                  dict(symbol="OTHER"), dict(frozen=True)])
def test_ato_non_executable_quote_keeps_closed_daily_count(monkeypatch, fault):
    view = view_at(monkeypatch, "REAL")
    status = old_status("REAL", "ATO")
    status["ticks"]["AAA"] = dict(symbol="AAA", price=97, timestamp=NOW.timestamp())
    status["ticks"]["AAA"].update(fault)
    view._refresh_rule_preview(status, "AAA")
    assert "WHIPSAW: 2/3" in view.preview_rule_phase3_detail.options["text"]
    assert "NẾN ĐÓNG" in view.preview_rule_phase3_detail.options["text"]
    assert not view._preview_rule_decision


@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
def test_native_p3_closed_ato_and_fresh_count_fit_without_resizing(ui_root, monkeypatch, scale):
    import tkinter as tk
    from tkinter import font as tkfont
    import customtkinter as ctk
    from viking_v2.dashboard.panels import DashboardPanelsMixin

    ctk.set_widget_scaling(scale)
    top = ctk.CTkToplevel(ui_root)
    top.geometry("1580x720+0+0")
    view = view_at(monkeypatch, "REAL")
    view._layout_preview_pages = lambda *_args: DashboardPanelsMixin._layout_preview_pages(view)
    view._loss_lock_preview = lambda *_args: dict(streak=0, threshold=3, locked=False, mode="TIMED")
    try:
        view._build_order_preview_tab(top)
        view._select_preview_tab("TỔNG QUAN")
        dimensions = None
        for phase in ("CLOSED", "ATO", "OPEN"):
            status = old_status("REAL", phase)
            if phase == "OPEN":
                status["ticks"]["AAA"] = dict(symbol="AAA", price=97, timestamp=NOW.timestamp())
            view._refresh_rule_preview(status, "AAA")
            settled = tk.BooleanVar(master=ui_root, value=False)
            ui_root.after(200, lambda: settled.set(True))
            ui_root.wait_variable(settled)
            ui_root.update_idletasks()
            label = view.preview_rule_phase3_detail
            assert "--/3" not in label.cget("text")
            assert ("KHÓA BUY" if phase == "OPEN" else "NẾN ĐÓNG") in label.cget("text")
            font = tkfont.Font(root=ui_root, font=label._label.cget("font"))
            assert font.measure(label.cget("text")) <= label.winfo_width()
            assert view.preview_loss_unlock.winfo_ismapped()
            assert view.preview_loss_unlock.cget("state") == "disabled"
            current = (view.preview_focus_panel.winfo_height(), view.preview_rule_phase3_card.winfo_height())
            if dimensions is not None:
                assert current == dimensions
            dimensions = current
    finally:
        top.destroy()
        ctk.set_widget_scaling(1.0)
