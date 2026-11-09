"""Manual WHIPSAW epochs: durable, scoped, shared by rule and preview, offline only."""
from copy import deepcopy
from datetime import datetime, timedelta
import time

import pytest

from support.tests.portfolio.test_whipsaw_preview import NOW, daily_rows, view_at, old_status
from support.tests.portfolio.test_loss_lock import Deferred, Preview
from support.tests.portfolio.test_priority_capital_and_block import _losses
from support.tests.ui.test_rule_capital_preview import Label, Value
from viking_v2.config import AppSettings
from viking_v2.dashboard.whipsaw_preview import whipsaw_preview_key
from viking_v2.rules.business import StaticRule, StaticRuleParameters, whipsaw_snapshot
from viking_v2.rules.state import RuleStateStore
from viking_v2.trading.market import VN_TZ, merge_tick_into_daily_bars
from viking_v2.trading.orders import OrderQueue
from viking_v2.trading.portfolio import PortfolioContextBuilder
from viking_v2.trading.state import TradeStateStore


def locked_rows():
    return merge_tick_into_daily_bars(daily_rows(), dict(symbol="AAA", price=97), now=NOW)


def unlock(store, mode="REAL", **kwargs):
    return store.unlock_whipsaw("AAA", mode, kwargs.pop("rows", locked_rows()),
        **(dict(fast=3, slow=6, window=7, limit=3, expected_reset_id="", now=NOW) | kwargs))


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_durable_epoch_scoped_and_preserves_other_state(tmp_path, mode):
    state = RuleStateStore(tmp_path / "rule.json")
    state.save_session_cross("AAA", mode, dict(profile="3/6", cross_id="USED", used=True))
    before = deepcopy(state.store.read())
    assert whipsaw_snapshot(locked_rows(), window=7)["whipsaw_crossovers"] == 3
    assert unlock(state, mode)
    after = state.store.read()
    assert {k: v for k, v in after.items() if k != "whipsaw_resets"} == {
        k: v for k, v in before.items() if k != "whipsaw_resets"}
    assert list(after["whipsaw_resets"]) == [f"{mode}|AAA"]
    record = state.whipsaw_reset("AAA", mode)
    assert record["previous_count"] == 3 and record["after_session"] == "2026-10-22"
    assert state.whipsaw_reset("OTHER", mode) == {}
    assert state.whipsaw_reset("AAA", "PAPER" if mode == "REAL" else "REAL") == {}
    restarted = RuleStateStore(tmp_path / "rule.json")
    assert restarted.whipsaw_reset("AAA", mode) == record
    for price in (97, 120, 90):
        rows = merge_tick_into_daily_bars(daily_rows(), dict(price=price), now=NOW)
        context = dict(symbol="AAA", bars=rows, signal_mode="REALTIME")
        result = StaticRule().evaluate(context, dict(whipsaw_reset=record)).details["entry_checks"]
        assert result["whipsaw_crossovers"] == 0
        assert result["whipsaw_reset_id"] == record["id"]
        # A new backtest has no account-local override unless explicitly supplied.
        assert StaticRule().evaluate(context, {}).details["entry_checks"]["whipsaw_reset_id"] == ""
    assert not unlock(state, mode)
    assert not unlock(state, mode, expected_reset_id=record["id"])
    assert state.whipsaw_reset("AAA", mode) == record


def test_new_daily_crosses_relock_then_roll_out_without_reseeding_ema(tmp_path):
    state = RuleStateStore(tmp_path / "rule.json")
    assert unlock(state)
    record, rows = state.whipsaw_reset("AAA", "REAL"), locked_rows()
    rows[-1]["closed"] = True
    day, counts = NOW.date(), []
    for price in (150, 50, 200):
        day += timedelta(days=1)
        while day.weekday() > 4:
            day += timedelta(days=1)
        rows.append(dict(time=datetime.combine(day, datetime.min.time(), VN_TZ).timestamp(), close=price))
        counts.append(whipsaw_snapshot(rows, window=7, reset=record)["whipsaw_crossovers"])
    assert counts == [1, 2, 3]
    assert unlock(state, rows=rows, expected_reset_id=record["id"], now=datetime.combine(day, datetime.min.time(), VN_TZ))
    for _ in range(8):
        day += timedelta(days=1)
        rows.append(dict(time=datetime.combine(day, datetime.min.time(), VN_TZ).timestamp(), close=200))
    assert whipsaw_snapshot(rows, window=7, reset=record)["whipsaw_crossovers"] == 0
    # A different EMA pair cannot reuse an operator's acknowledgement of the old pair.
    assert whipsaw_snapshot(rows, 2, 5, 7, reset=record)["whipsaw_reset_id"] == ""
    assert whipsaw_snapshot(locked_rows(), window=3, reset=record)["whipsaw_crossovers"] == 0


def test_reset_only_opens_whipsaw_guard_and_never_changes_exit_priority(tmp_path):
    state, rows = RuleStateStore(tmp_path / "rule.json"), locked_rows()
    rows[-1]["closed"] = True
    later = NOW + timedelta(days=1)
    rows.append(dict(time=later.replace(hour=0, minute=0).timestamp(), close=150, closed=True))
    rule = StaticRule(StaticRuleParameters(buy_signal_use_rsi=False, indicator_exit_policy="AUTO",
        buy_signal_session_cross_enabled=False, buy_window_enabled=False))
    context = dict(symbol="AAA", bars=rows, signal_mode="REALTIME", confirmed_market_state="UPTREND")
    portfolio = dict(available_capital=50_000_000)
    assert rule.evaluate(context, portfolio).reason == "WHIPSAW_LOCK"
    assert unlock(state, rows=rows, now=later)
    portfolio["whipsaw_reset"] = state.whipsaw_reset("AAA", "REAL")
    assert rule.evaluate(context, portfolio).action == "BUY"
    assert rule.evaluate(context, dict(portfolio, loss_blocked=True)).reason == "LOCKED_AFTER_LOSSES"
    assert rule.evaluate(context, dict(portfolio, pending_buy=True)).reason == "BUY_ALREADY_PENDING"
    assert rule.evaluate(context, dict(portfolio, available_capital=0)).reason == "NO_AVAILABLE_CAPITAL"
    context["bars"] = locked_rows()
    portfolio["position"] = dict(quantity=500, avg_price=100, current_price=90, sellable=True,
        managed_by_bot=True, em_modes=["IND_EXIT"], sl_enabled=True)
    stop = rule.evaluate(context, portfolio)
    assert stop.action == "SELL" and stop.event == "STOP_LOSS"
    portfolio["position"].update(sl_enabled=False, current_price=99)
    e = rule.evaluate(context, portfolio)
    assert e.action == "SELL" and e.event == "INDICATOR_EXIT"


def test_invalid_candle_dates_and_other_process_cannot_reuse_reset_epoch(tmp_path):
    state = RuleStateStore(tmp_path / "rule.json")
    other = RuleStateStore(tmp_path / "rule.json")
    assert unlock(state)
    assert not unlock(other)
    record, rows = state.whipsaw_reset("AAA", "REAL"), locked_rows()
    rows[-1].pop("time")
    snapshot = whipsaw_snapshot(rows, window=7, reset=record)
    assert snapshot["whipsaw_crossovers"] == snapshot["whipsaw_raw_crossovers"] == 3
    assert snapshot["whipsaw_reset_id"] == ""


@pytest.mark.parametrize("fault", ["SHORT", "DUPLICATE", "UNSORTED", "NO_DATE", "NAN", "FUTURE", "STALE_ID", "LIMIT"])
def test_unverifiable_or_unlocked_evidence_cannot_reset(tmp_path, fault):
    state, rows, args = RuleStateStore(tmp_path / "rule.json"), locked_rows(), {}
    if fault == "SHORT": rows = rows[-3:]
    if fault == "DUPLICATE": rows.append(dict(rows[-1]))
    if fault == "UNSORTED": rows.reverse()
    if fault == "NO_DATE": rows[-1].pop("time")
    if fault == "NAN": rows[-1]["close"] = float("inf")
    if fault == "FUTURE": rows[-1]["time"] = NOW.timestamp() + 86400
    if fault == "STALE_ID": args["expected_reset_id"] = "old"
    if fault == "LIMIT": args["limit"] = 9
    before = deepcopy(state.store.read())
    assert not unlock(state, rows=rows, **args)
    assert state.store.read() == before


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_portfolio_supplies_same_epoch_and_loss_unlock_stays_independent(tmp_path, mode):
    state = RuleStateStore(tmp_path / "rule.json")
    trades = TradeStateStore(tmp_path / "trades.json", loss_lock_policy=lambda: (3, "BLOCK"))
    _losses(trades, "AAA", mode)
    queue = OrderQueue(tmp_path / "orders.json")
    before = deepcopy(trades.store.read())
    assert unlock(state, mode)
    assert trades.store.read() == before
    portfolio = PortfolioContextBuilder(queue, trades, state).build("AAA", execution_mode=mode,
        balance=dict(nav=50_000_000, available_cash=50_000_000), positions=[], tick=dict(price=97),
        exposure=1, max_positions=4, loss_lock_mode="BLOCK")
    assert portfolio["whipsaw_reset"] == state.whipsaw_reset("AAA", mode)
    assert portfolio["loss_blocked"]
    result = StaticRule().evaluate(dict(symbol="AAA", bars=locked_rows(), signal_mode="REALTIME"), portfolio)
    assert result.details["entry_checks"]["whipsaw_crossovers"] == 0
    assert result.action != "BUY"
    record = deepcopy(state.whipsaw_reset("AAA", mode))
    assert trades.unlock_loss_lock("AAA", mode, lock_mode="BLOCK")
    assert state.whipsaw_reset("AAA", mode) == record
    assert not queue.list_all()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_preview_replaces_pre_reset_fresh_decision_without_reviving_buy(tmp_path, monkeypatch, mode):
    view = view_at(monkeypatch, mode)
    state = RuleStateStore(tmp_path / "rule.json")
    assert unlock(state, mode)
    view._whipsaw_reset_preview = state.whipsaw_reset
    view.preview_whipsaw_unlock = Label()
    status = old_status(mode, "OPEN")
    status["ticks"]["AAA"] = dict(symbol="AAA", price=97, timestamp=NOW.timestamp())
    status["decisions_by_mode"][mode]["AAA"]["details"]["updated_at"] = NOW.timestamp()
    view._refresh_rule_preview(status, "AAA")
    assert "WHIPSAW: 0/3" in view.preview_rule_phase3_detail.options["text"]
    assert view.preview_whipsaw_unlock.options["state"] == "disabled"
    assert "2026-10-22" in view._whipsaw_preview_hint()
    view._whipsaw_reset_preview = lambda *_args: dict(error=True)
    view._refresh_rule_preview(status, "AAA")
    assert view.preview_whipsaw_unlock.options["state"] == "disabled"


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("change", ["LIMIT", "OFF", "EMA_OFF"])
def test_preview_invalidates_old_guard_configuration(monkeypatch, mode, change):
    view = view_at(monkeypatch, mode)
    view.preview_whipsaw_unlock = Label()
    status = old_status(mode, "ATO")
    details = status["decisions_by_mode"][mode]["AAA"]["details"]
    details["updated_at"] = NOW.timestamp()
    details["entry_checks"].update(whipsaw_enabled=True, whipsaw_limit=3,
                                  whipsaw_window=7, buy_signal_use_ema=True)
    if change == "LIMIT": view.settings.rule_parameters["whipsaw_n"] = 5
    if change == "OFF": view.settings.rule_parameters["whipsaw_enabled"] = False
    if change == "EMA_OFF": view.settings.rule_parameters["buy_signal_use_ema"] = False
    view._refresh_rule_preview(status, "AAA")
    label = view.preview_rule_phase3_detail.options["text"]
    assert "99/" not in label
    assert {"LIMIT": "2/5", "OFF": "OFF", "EMA_OFF": "EMA OFF"}[change] in label
    assert view.preview_whipsaw_unlock.options["state"] == "disabled"


def test_unlock_requires_matching_local_daily_evidence(monkeypatch):
    view = view_at(monkeypatch, "REAL")
    view.preview_whipsaw_unlock = Label()
    status = old_status("REAL", "ATO")
    details = status["decisions_by_mode"]["REAL"]["AAA"]["details"]
    details["updated_at"] = NOW.timestamp()
    details["entry_checks"].update(whipsaw_crossovers=3, whipsaw_limit=3, whipsaw_window=7)
    view._refresh_rule_preview(status, "AAA")
    assert "WHIPSAW: 3/3" in view.preview_rule_phase3_detail.options["text"]
    assert view._preview_whipsaw_candidate["count"] == 2
    assert view.preview_whipsaw_unlock.options["state"] == "disabled"


def action_view(tmp_path):
    view = Preview()
    view.running, view.settings = True, AppSettings()
    view.symbol, view.mode = Value("AAA"), Value("REAL")
    view.rule_state = RuleStateStore(tmp_path / "rule.json")
    view._position_read_executor, view.preview_whipsaw_unlock = Deferred(), Label()
    view._post_ui = lambda fn: fn()
    view._update_order_preview = lambda: None
    view._log = lambda *_args: None
    view._preview_whipsaw_candidate = dict(
        key=whipsaw_preview_key("AAA", "REAL", view.settings.rule_parameters), rows=locked_rows(),
        reset_id="", reset_loaded=True, checked_at=time.monotonic(), ready=True, locked=True, count=3)
    return view


def test_async_read_ignores_changed_selection_and_old_epoch(tmp_path, monkeypatch):
    view = action_view(tmp_path)
    assert view._whipsaw_reset_preview("AAA", "REAL") is None
    view.mode.value = "PAPER"
    view._position_read_executor.finish()
    assert not getattr(view, "_whipsaw_preview_cache", {})
    view.mode.value = "REAL"
    view._whipsaw_preview_retry_after = 0
    assert view._whipsaw_reset_preview("AAA", "REAL") is None
    view._whipsaw_preview_generation = 1
    view._position_read_executor.finish()
    assert not getattr(view, "_whipsaw_preview_cache", {})


@pytest.mark.parametrize("fault", ["CANCEL", "SYMBOL", "BOOK", "CONFIG", "EXPIRED", "READ_ERROR", "BUSY", "SUCCESS", "WRITE_ERROR"])
def test_button_scope_confirmation_and_write_errors(tmp_path, monkeypatch, fault):
    view = action_view(tmp_path)
    candidate = view._preview_whipsaw_candidate
    if fault == "SYMBOL": view.symbol.value = "OTHER"
    if fault == "BOOK": view.mode.value = "PAPER"
    if fault == "CONFIG": view.settings.rule_parameters["whipsaw_n"] = 6
    if fault == "EXPIRED": candidate["checked_at"] -= 10
    if fault == "READ_ERROR": candidate["reset_loaded"] = False
    if fault == "BUSY": view._whipsaw_unlock_busy = True
    if fault == "WRITE_ERROR":
        view.rule_state.unlock_whipsaw = lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("offline"))
    monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *_args, **_kwargs: fault != "CANCEL")
    view._unlock_preview_whipsaw()
    if fault not in {"SUCCESS", "WRITE_ERROR"}:
        assert not view._position_read_executor.jobs
    else:
        assert view._whipsaw_unlock_busy
        view._unlock_preview_whipsaw()  # Double-click cannot enqueue another write.
        assert len(view._position_read_executor.jobs) == 1
        view._position_read_executor.finish()
        assert not view._whipsaw_unlock_busy
    assert bool(view.rule_state.whipsaw_reset("AAA", "REAL")) == (fault == "SUCCESS")
    assert not view.rule_state.whipsaw_reset("AAA", "PAPER")
    assert not view.rule_state.whipsaw_reset("OTHER", "REAL")


@pytest.mark.parametrize("scale", [1., 1.5, 2.])
def test_native_both_buttons_are_visible_independent_and_fit(ui_root, monkeypatch, scale):
    import tkinter as tk
    import customtkinter as ctk
    from tkinter import font as tkfont
    from viking_v2.dashboard.panels import DashboardPanelsMixin

    ctk.set_widget_scaling(scale)
    top = ctk.CTkToplevel(ui_root)
    top.geometry("1440x720+0+0")
    view = view_at(monkeypatch, "REAL")
    view._layout_preview_pages = lambda *_args: DashboardPanelsMixin._layout_preview_pages(view)
    view._whipsaw_reset_preview = lambda *_args: {}
    view._loss_lock_preview = lambda *_args: dict(streak=0, threshold=3, locked=False, mode="TIMED")
    try:
        view._build_order_preview_tab(top)
        view._select_preview_tab("TỔNG QUAN")
        status = old_status("REAL", "OPEN")
        status["ticks"]["AAA"] = dict(symbol="AAA", price=97, timestamp=NOW.timestamp())
        view._refresh_rule_preview(status, "AAA")
        settled = tk.BooleanVar(master=ui_root, value=False)
        ui_root.after(220, lambda: settled.set(True))
        ui_root.wait_variable(settled)
        top.update_idletasks()
        for label, button in ((view.preview_rule_phase3_detail, view.preview_whipsaw_unlock),
                              (view.preview_loss_label, view.preview_loss_unlock)):
            assert button.winfo_ismapped()
            assert label.winfo_rootx() + label.winfo_width() <= button.winfo_rootx()
            font = tkfont.Font(root=ui_root, font=label._label.cget("font"))
            assert font.measure(label.cget("text")) <= label.winfo_width()
            assert button.winfo_x() + button.winfo_width() <= button.master.winfo_width()
        assert view.preview_whipsaw_unlock.cget("state") == "normal"
        assert view.preview_loss_unlock.cget("state") == "disabled"
    finally:
        top.destroy()
        ctk.set_widget_scaling(1.)
