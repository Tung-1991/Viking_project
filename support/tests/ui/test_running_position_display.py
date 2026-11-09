"""Related regression cases; fixtures and assertions are preserved."""
from copy import deepcopy
from types import SimpleNamespace
import time
import customtkinter as ctk
import pytest
from support.tests.ui.test_demo_order_display import table_subject
from support.tests.signals.test_buy_watch import watch
from support.tests.signals.test_buy_watch import seed, observe
from viking_v2.models import TradeCycle
from viking_v2.rules.state import RuleStateStore
from viking_v2.trading.state import TradeStateStore
from viking_v2.trading.orders import OrderQueue
from datetime import datetime
from tkinter import ttk
from viking_v2.dashboard.position_status import position_status, settlement_note
from viking_v2.dashboard.tables import RUNNING_WIDTHS
from viking_v2.models import OrderIntent
from viking_v2.trading.market import VN_TZ


@pytest.mark.parametrize("mode,fetch_history", [("REAL", False), ("REAL", True), ("PAPER", False)])
def test_running_sell_pnl_is_visible_without_opening_history_and_slow_accounting_never_blocks_tk(ui_root, mode, fetch_history):
    from concurrent.futures import ThreadPoolExecutor
    from queue import SimpleQueue
    import threading
    from support.tests.history.test_history_realized_pnl import scenario, sell_request
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 21150, 7605, 0, "B"),
                            (15, "13:30:00", "SELL", 100, 21550, 2586, 2155, "S")])
    cycle.execution_mode = mode
    for row in rows:
        row["execution_mode"] = mode
    if fetch_history:
        rows[0].pop("fill_price_vnd")
    intent = sell_request(cycle, "S", 100, mode=mode)
    row = dict(symbol=cycle.symbol, tradeId=cycle.id, openQuantity=200, tradeQuantity=200,
               costPrice=21150, marketPrice=99999, price_unit="VND")
    app, tree = table_subject(ui_root, mode, positions=[row], cycles=[cycle], items=[intent])
    app.running = True
    app.bridge = SimpleNamespace(read_status=lambda: {})
    callbacks = SimpleQueue()
    app._post_ui = callbacks.put
    entered, release = threading.Event(), threading.Event()
    ui_thread = threading.get_ident()
    before = deepcopy((rows, cycle.to_dict(), intent.to_dict()))
    history_calls = []
    def read():
        assert threading.get_ident() != ui_thread
        entered.set()
        assert release.wait(3)
        return rows
    def load_history(start, end):
        assert threading.get_ident() != ui_thread
        history_calls.append((start, end))
        return [dict(id=oid, symbol=cycle.symbol, side=side, quantity=qty, fillQuantity=qty,
            orderStatus="Filled", createdAt=stamp, price_unit="VND", averagePrice=price, fee=fee, tax=tax)
            for oid, side, qty, stamp, price, fee, tax in [("B", "BUY", 300, rows[0]["timestamp"], 21150, 7605, 0),
                                                        ("S", "SELL", 100, rows[1]["timestamp"], 21550, 2586, 2155)]]
    app.daily_fees = SimpleNamespace(history=SimpleNamespace(read_all=read))
    if fetch_history:
        app.real = SimpleNamespace(get_order_history=load_history)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            app._io_executor = executor
            started = time.monotonic()
            app._render_tables({})
            assert time.monotonic() - started < 1
            assert entered.wait(1)
            assert "ĐANG TÍNH" in tree.set("LOCAL:"+intent.id, "PnL_MAE_MFE")
            heartbeat = []
            ui_root.after_idle(lambda: heartbeat.append(True))
            ui_root.update()
            assert heartbeat == [True]
            release.set()
            callbacks.get(timeout=3)()
            text = tree.set("LOCAL:"+intent.id, "PnL_MAE_MFE")
            assert "PnL CHỐT +32,724đ (+1.55%) · SAU PHÍ" in text
            assert "KHỚP 100/100 CP @21,550" in text and "xem LỊCH SỬ" not in text
            assert "~" not in tree.set("LOCAL:"+intent.id, "CostInfo")
            assert len(history_calls) == (1 if fetch_history else 0)
            for _ in range(3):
                app._render_tables({})
            assert len(history_calls) == (1 if fetch_history else 0)
            assert (rows, cycle.to_dict(), intent.to_dict()) == before
    finally:
        release.set()
        app.running = False
        tree.destroy()


def test_running_sell_shows_gross_pnl_and_estimated_costs_while_dnse_fees_are_missing(ui_root):
    from support.tests.history.test_history_realized_pnl import scenario, sell_request
    from viking_v2.dashboard.sell_pnl import sell_pnl_projection
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 21150, 0, 0, "B"),
                            (15, "13:30:00", "SELL", 100, 21550, 0, 0, "S")])
    for row in rows:
        row.update(fee_known=False, tax_known=False)
    intent = sell_request(cycle, "S", 100)
    app, tree = table_subject(ui_root, items=[intent], cycles=[cycle])
    app._running_sell_results = lambda *_: (sell_pnl_projection(rows, {}, [cycle], [intent]), False)
    app._cached_fee_rate = lambda *_: .0012
    try:
        app._render_tables({})
        text = tree.set("LOCAL:"+intent.id, "PnL_MAE_MFE")
        assert text.startswith("PnL CHỐT +40,000đ (+1.89%) · TRƯỚC PHÍ")
        assert "SAU PHÍ: CHỜ XÁC NHẬN" in text and "@21,550" in text
        assert tree.set("LOCAL:"+intent.id, "CostInfo") == "PHÍ ~2.6K\nTHUẾ ~2.2K\nCHỜ XÁC NHẬN"
        assert tree._viking_sell_pnl["LOCAL:"+intent.id] == 40000
    finally:
        tree.destroy()


def test_stale_sell_pnl_worker_cannot_attach_old_result_after_fill_quantity_changes(ui_root):
    from concurrent.futures import Future
    from queue import SimpleQueue
    from support.tests.history.test_history_realized_pnl import scenario, sell_request
    rows, cycle = scenario([(12, "14:05:00", "BUY", 300, 21150, 0, 0, "B"),
                            (15, "13:30:00", "SELL", 100, 21550, 0, 0, "S")])
    intent = sell_request(cycle, "S", 100)
    app, tree = table_subject(ui_root, items=[intent], cycles=[cycle])
    app.running = True
    app.daily_fees = SimpleNamespace(history=SimpleNamespace(read_all=lambda: rows))
    app.bridge = SimpleNamespace(read_status=lambda: {})
    callbacks, jobs = SimpleQueue(), []
    app._post_ui = callbacks.put
    def submit(work):
        future = Future()
        jobs.append((work, future))
        return future
    app._io_executor = SimpleNamespace(submit=submit)
    try:
        app._render_tables({})
        assert len(jobs) == 1
        intent.filled_quantity, intent.remaining_quantity = 50, 50
        app._render_tables({})
        assert len(jobs) == 1
        work, future = jobs[0]
        future.set_result(work())
        callbacks.get(timeout=1)()
        assert getattr(app, "_running_pnl_values", {}) == {}
        assert not app._running_pnl_busy
        assert "+40,000" not in tree.set("LOCAL:"+intent.id, "PnL_MAE_MFE")
    finally:
        app.running = False
        tree.destroy()


# running pnl refresh
def quote(price=22.4, **changes):
    return {"symbol": "HDB", "price": price, "source": "WS", "timestamp": time.time(),
            "boardId": "G1", "price_source": "MATCH", **changes}


def holding(mode="REAL", *, quantity=400, market=22.65):
    cycle = TradeCycle("HDB-" + mode, "HDB", execution_mode=mode, sl_enabled=True)
    cycle.record_buy_fill(quantity, 22.65, fee=quantity * 22.65 * 1000 * .0012)
    row = dict(symbol="HDB", tradeId=cycle.id, openQuantity=quantity, tradeQuantity=quantity,
               costPrice=22650, marketPrice=market * 1000, price_unit="VND")
    return cycle, row


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_same_symbol_positions_render_own_cost_stop_pnl_and_actions(ui_root, mode):
    first = TradeCycle("first", "HDB", execution_mode=mode, sl_enabled=True)
    second = TradeCycle("second", "HDB", execution_mode=mode, sl_enabled=True)
    first.record_buy_fill(100, 70)
    second.record_buy_fill(100, 80)
    rows = [dict(symbol="HDB", openQuantity=200, tradeQuantity=200, costPrice=75, marketPrice=76,
                 breakEvenPrice=75.1, buyFee=99999)]
    app, tree = table_subject(ui_root, mode, positions=rows, cycles=[first, second])
    try:
        app._render_tables({"ticks": {"HDB": quote(76)}})
        roots = tree.get_children()
        assert len(roots) == 2
        by_trade = {app._running_row_actions[mode][iid]["trade_id"]: iid for iid in roots}
        assert set(by_trade) == {"first", "second"}
        assert tree.item(by_trade["first"], "tags") == ("position_profit",)
        assert tree.item(by_trade["second"], "tags") == ("position_loss",)
        assert "TRƯỚC PHÍ" in tree.set(by_trade["first"], "PnL_MAE_MFE")
        assert "TRƯỚC PHÍ" in tree.set(by_trade["second"], "PnL_MAE_MFE")
        assert "67,550" in tree.set(by_trade["first"], "Targets")
        assert "77,200" in tree.set(by_trade["second"], "Targets")
        assert app._running_row_actions[mode][by_trade["first"]]["position"]["openQuantity"] == 100
        assert app._running_row_actions[mode][by_trade["second"]]["position"]["openQuantity"] == 100
    finally:
        tree.destroy()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("cached", [0, None, 999999, float("nan")])
def test_new_price_wins_over_cached_pnl_and_keeps_costs_separate(ui_root, monkeypatch, mode, cached):
    monkeypatch.setattr("viking_v2.config.PAPER_SELL_FEE_RATE", .001)
    monkeypatch.setattr("viking_v2.config.PAPER_SELL_TAX_RATE", .001)
    cycle, row = holding(mode)
    app, tree = table_subject(ui_root, mode, positions=[row], cycles=[cycle])
    app._cached_fee_rate = lambda *_: .0012
    metrics = dict(current_net_pnl=cached, market_price=22.65)
    app.rule_state = SimpleNamespace(position_metrics=lambda *_: metrics)
    before = cycle.to_dict(), deepcopy(row)
    try:
        app._render_tables({"ticks": {"HDB": quote()}})
        iid, = tree.get_children()
        assert "-100,000đ (-1.10%) · TRƯỚC PHÍ" in tree.set(iid, "PnL_MAE_MFE")
        assert "ĐÃ GHI 10.9K" in tree.set(iid, "CostInfo")
        assert ("~17.9K" if mode == "PAPER" else "~19.7K") in tree.set(iid, "CostInfo")
        assert tree.item(iid, "tags") == ("position_loss",)
        assert "SL -3.5% -317.1K @ 21,857" in tree.set(iid, "Targets")
        assert (cycle.to_dict(), row) == before
    finally:
        tree.destroy()


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_remaining_loss_excludes_realized_profit_and_uses_remaining_capital(ui_root, mode):
    cycle, row = holding(mode, quantity=600, market=22.4)
    cycle.record_sell_fill(200, 23.45, fee=10500)
    row.update(openQuantity=400, tradeQuantity=400)
    app, tree = table_subject(ui_root, mode, positions=[row], cycles=[cycle])
    app.rule_state = SimpleNamespace(position_metrics=lambda *_: {"current_net_pnl": 0})
    try:
        app._render_tables({})
        iid, = tree.get_children()
        assert "-100,000đ (-1.10%) · TRƯỚC PHÍ" in tree.set(iid, "PnL_MAE_MFE")
        assert tree.item(iid, "tags") == ("position_loss",)
        hint = tree._viking_row_hints[iid]["PnL_MAE_MFE"]
        assert "PNL CHỐT trong LỊCH SỬ" in hint and "Đang giữ" in hint and "-100,000đ" in hint
        assert "Đã chốt trước phí:" not in hint and "vốn còn giữ = -1.10%" in hint
        assert cycle.net_pnl == 133192 and cycle.sold_quantity == 200 and cycle.fees_paid == 26808
    finally:
        tree.destroy()


def test_missing_market_price_shows_wait_instead_of_fake_break_even(ui_root):
    cycle, row = holding(market=0)
    row["breakEvenPrice"] = 22740
    app, tree = table_subject(ui_root, positions=[row], cycles=[cycle])
    try:
        app._render_tables({})
        iid, = tree.get_children()
        text = tree.set(iid, "PnL_MAE_MFE")
        assert "CHỜ GIÁ" in text and "+0đ" not in text
    finally:
        tree.destroy()


@pytest.mark.parametrize("market", [0, 22.65])
def test_persisted_mark_survives_missing_tick_without_resetting_to_entry(ui_root, market):
    cycle, row = holding(market=market)
    app, tree = table_subject(ui_root, positions=[row], cycles=[cycle])
    metrics = dict(market_price=22.4, current_net_pnl=0, updated_at=time.time(), market_data_policy="G1_MATCH_V1")
    app.rule_state = SimpleNamespace(position_metrics=lambda *_: dict(metrics))
    try:
        app._render_tables({})
        iid, = tree.get_children()
        assert "-100,000đ" in tree.set(iid, "PnL_MAE_MFE")
        assert "GIÁ LƯU" in tree._viking_row_hints[iid]["PnL_MAE_MFE"]
    finally:
        tree.destroy()


@pytest.mark.parametrize("change", [{"stale": True}, {"boardId": "G4"}, {"price_source": "EXPECTED"},
                                    {"symbol": "CTS"}, {"timestamp": 1}, {"price": float("nan")},
                                    {"price": float("inf")}])
def test_bad_quote_never_replaces_account_market_price(ui_root, change):
    cycle, row = holding(market=22.4)
    app, tree = table_subject(ui_root, positions=[row], cycles=[cycle])
    try:
        app._render_tables({"ticks": {"HDB": {**quote(999), **change}}})
        iid, = tree.get_children()
        assert "-100,000đ" in tree.set(iid, "PnL_MAE_MFE")
    finally:
        tree.destroy()


@pytest.mark.parametrize("market,expected,tag", [(22.4, "-100,000đ (-1.10%)", "position_loss"),
                                               (22.65, "+0đ (+0.00%)", "position_flat")])
def test_sold_profit_cannot_offset_open_loss_or_create_false_profit_at_entry(ui_root, market, expected, tag):
    cycle = TradeCycle("T", "HDB", execution_mode="REAL")
    cycle.record_buy_fill(600, 22.65)
    cycle.record_sell_fill(200, 23.15)
    _, row = holding(market=market)
    row["tradeId"] = cycle.id
    app, tree = table_subject(ui_root, positions=[row], cycles=[cycle])
    app.rule_state = SimpleNamespace(position_metrics=lambda *_: {"current_net_pnl": 999999})
    try:
        app._render_tables({})
        iid, = tree.get_children()
        assert expected in tree.set(iid, "PnL_MAE_MFE")
        assert tree.item(iid, "tags") == (tag,)
        hint = tree._viking_row_hints[iid]["PnL_MAE_MFE"]
        assert "Đã chốt trước phí:" not in hint and "LỊCH SỬ" in hint
        assert cycle.net_pnl == 100000
    finally:
        tree.destroy()


def test_lagging_quantity_shows_synchronization_wait_instead_of_mixing_two_positions(ui_root):
    cycle, row = holding(market=22.4)
    row.update(openQuantity=500, tradeQuantity=500, breakEvenPrice=22740)
    app, tree = table_subject(ui_root, positions=[row], cycles=[cycle])
    try:
        app._render_tables({})
        iid, = tree.get_children()
        assert "PnL CHỜ ĐỒNG BỘ KL" in tree.set(iid, "PnL_MAE_MFE")
        assert "Sổ khớp còn 400 CP; DNSE 500 CP" in tree._viking_row_hints[iid]["PnL_MAE_MFE"]
    finally:
        tree.destroy()


@pytest.mark.parametrize("scale", [1., 1.5, 2.])
def test_horizontal_scroll_and_offscreen_refresh_preserve_pnl_and_order_data(ui_root, scale):
    old_scale = ctk.ScalingTracker.widget_scaling
    ctk.set_widget_scaling(scale)
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("1100x360")
    cycle, row = holding(market=22.4)
    app, tree = table_subject(top, positions=[row], cycles=[cycle])
    app.rule_state = SimpleNamespace(position_metrics=lambda *_: {"current_net_pnl": 0})
    tree.pack(fill="both", expand=True)
    before = cycle.to_dict(), deepcopy(row)
    try:
        app._render_tables({"ticks": {"HDB": quote()}})
        top.update()
        iid, = tree.get_children()
        tree.selection_set(iid)
        cells = tree._viking_table_cells
        for index in range(24):
            tree.xview_moveto(0 if index % 2 else 1)
            top.update_idletasks()
            # Update a value while its column is outside the viewport.
            price, expected = (22.4, "-100,000đ") if index % 2 else (22.5, "-60,000đ")
            app._render_tables({"ticks": {"HDB": quote(price)}})
            top.update_idletasks()
            tree.xview_moveto(.35)
            top.update_idletasks()
            cells.draw()
            assert expected in tree.set(iid, "PnL_MAE_MFE")
            item = cells.text_items[iid, "PnL_MAE_MFE"]
            assert expected in cells.canvas.itemcget(item, "text")
            assert cells.canvas.itemcget(item, "state") != "hidden"
            assert tree.selection() == (iid,)
            assert (cycle.to_dict(), row) == before
    finally:
        top.destroy()
        ctk.set_widget_scaling(old_scale)


def test_scroll_and_reopen_preserve_real_ledger_and_saved_reference_buy(ui_root, watch):
    p = watch
    seed(p, 20.45)
    reference = observe(p, 20.9)
    cycle = p.trades.create("HDB", p.mode, trade_id="HDB-HELD", sl_enabled=True)
    p.trades.record_buy_fill(cycle.id, 400, 22.65, fee=10872)
    p.rules.update_position_metrics("HDB", cycle.id, profit_pct=(22.4 / 22.65 - 1) * 100,
        market_price=22.4, net_pnl=0, entry_notional_vnd=9060000, market_data_policy="G1_MATCH_V1")
    _, row = holding(p.mode)
    row["tradeId"] = cycle.id
    ledger_before = p.trades.get(cycle.id).to_dict()
    metrics_before = p.rules.position_metrics("HDB", cycle.id)
    values_before = None
    for _ in range(2):
        # Reopen all three stores, as a new app instance would.
        trades = TradeStateStore(p.trades.store.path)
        rules = RuleStateStore(p.rules.store.path)
        queue = OrderQueue(p.queue.store.path)
        top = ctk.CTkToplevel(ui_root)
        top.transient("")
        top.geometry("1100x360")
        app, tree = table_subject(top, p.mode, positions=[row])
        app.trade_state, app.rule_state, app.queue = trades, rules, queue
        tree.pack(fill="both", expand=True)
        try:
            app._render_tables({})
            top.update()
            values = {iid: tree.item(iid, "values") for iid in tree.get_children()}
            if values_before is None:
                values_before = values
            assert values == values_before and len(values) == 2
            reference_id = "LOCAL:" + reference.id
            assert "PnL GĐ" in tree.set(reference_id, "PnL_MAE_MFE")
            position_id, = [iid for iid in values if iid != reference_id]
            assert "+0đ" not in tree.set(position_id, "PnL_MAE_MFE").splitlines()[0]
            for step in range(24):
                tree.xview_moveto((step % 4) / 3)
                top.update_idletasks()
                assert {iid: tree.item(iid, "values") for iid in tree.get_children()} == values
            assert trades.get(cycle.id).to_dict() == ledger_before
            assert rules.position_metrics("HDB", cycle.id) == metrics_before
            assert queue.get(reference.id).to_dict() == reference.to_dict()
            assert not p.broker.sent
        finally:
            top.destroy()


# running table details
def status(**changes):
    args = dict(symbol="HDB", mode="REAL", quantity=400, sellable=0, settle="2026-10-15",
                price=23, entry=22.65, sl_enabled=True, sl_price=21.85725, tp_price=0, tp_pct=0,
                params={"normal_dynamic_enabled": True}, decision={}, normal_enabled=True,
                indicator_enabled=True, paused=False, protect_mode="AUTO", normal_state="WAIT",
                history_untrusted=False, now=datetime(2026, 10, 15, 11, 40, tzinfo=VN_TZ))
    args.update(changes)
    before = deepcopy(args)
    result = position_status(**args)
    assert args == before
    return result


def test_real_date_only_does_not_invent_a_settlement_hour_or_release_stock():
    text, hint = status()
    assert "BÁN ĐƯỢC 0 CP" in text and "CHỜ VỀ 400 CP" in text
    assert "15/10" in text and "CHỜ DNSE XÁC NHẬN" in text
    assert "13:00" not in text + hint
    assert "Chờ đánh giá vị thế mới từ daemon" in text
    assert "Chưa có yêu cầu SELL" in hint and "SL 21,857" in hint
    assert "ACCUMULATION" not in hint and "WAIT" not in hint


@pytest.mark.parametrize("mode,settle,expected", [
    ("PAPER", "2026-10-15", "CÒN 1g20p"),
    ("REAL", "2026-10-15T12:00:00+07:00", "CÒN 20p"),
    ("REAL", "2026-10-15T11:00:00+07:00", "CHỜ CẬP NHẬT"),
    ("REAL", "", "Chưa có lịch về"),
])
def test_countdown_uses_only_the_paper_schedule_or_a_provided_api_time(mode, settle, expected):
    text, hint = status(mode=mode, settle=settle)
    assert expected in text and "BÁN ĐƯỢC 0 CP" in text
    assert len(text.splitlines()) == 3


@pytest.mark.parametrize("phase", ["hold", "protect", "e", "sell"])
@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_settlement_date_remains_visible_with_exit_focus_or_cached_sell(mode, phase):
    from viking_v2.dashboard.position_status import compact_position_reason
    changes = dict(mode=mode, settle="2026-10-16")
    if phase == "protect":
        changes.update(normal_state="DYN", decision={"details": {
            "normal_trigger_price": 23.046, "protection_stage": "DYN", "normal_mfe_pct": 2.43}})
    elif phase == "e":
        changes.update(params={"indicator_exit_policy": "AUTO"},
                       decision={"signal": "SELL", "details": {}})
    elif phase == "sell":
        changes["pending_close"] = OrderIntent("E-wait", "HDB", "SELL", 400, "MARKET",
            execution_mode=mode, action="CLOSE", reason="INDICATOR_EXIT", status="WAITING_SETTLEMENT")
    text, hint = status(**changes)
    reason, _ = compact_position_reason(text)
    assert "16/10" in text.splitlines()[0]
    assert reason.startswith("VỀ:") and "16/10" in reason[:30]
    assert reason.count("16/10") == 1
    if mode == "REAL":
        assert "13:00" not in text + hint
    else:
        assert "13:00" in text
    if phase == "sell":
        assert "SELL CHỜ CỔ" in reason and "Khớp 0/400 CP" in reason


def test_real_missing_api_date_estimates_the_held_fill_dates_without_changing_sellable():
    cycle = TradeCycle("MSN-T", "MSN", execution_mode="REAL", independent_entry=True,
                       entry_quantity=400, open_quantity=300, sold_quantity=100,
                       buy_fills=[{"at": datetime(2026, 11, 5, 13, tzinfo=VN_TZ).timestamp(), "quantity": 200},
                                  {"at": datetime(2026, 11, 6, 13, tzinfo=VN_TZ).timestamp(), "quantity": 200}])
    before = deepcopy(cycle.to_dict())
    changes = dict(symbol="MSN", quantity=300, settle="", cycle=cycle,
                   now=datetime(2026, 11, 9, 14, tzinfo=VN_TZ),
                   working_dates=["2026-11-05", "2026-11-06", "2026-11-09", "2026-11-10"])
    text, hint = status(**changes)
    assert "DỰ KIẾN 09/11–10/11" in text and "BÁN ĐƯỢC 0 CP" in text
    text, hint = status(**changes, sellable=100)
    assert "DỰ KIẾN 10/11" in text and "09/11" not in text
    assert "10/11/2026" in hint and "ngày khớp mua" in hint
    assert cycle.to_dict() == before


@pytest.mark.parametrize("calendar,holidays,expected", [
    (["2026-11-09", "2026-11-10"], (), "T+2 09/11"),
    (None, ("2026-11-06",), "DỰ KIẾN 10/11"),
    ([], (), "Chưa đủ lịch T+2"),
    (["2026-11-05", "2026-11-06"], (), "Chưa đủ lịch T+2"),
])
def test_estimated_t2_handles_forward_only_calendar_weekends_holidays_and_short_calendar(calendar, holidays, expected):
    cycle = TradeCycle("VIX-T", "VIX", execution_mode="REAL", entry_quantity=800, open_quantity=800,
        buy_fills=[{"at": datetime(2026, 11, 5, 13, 25, tzinfo=VN_TZ).timestamp(), "quantity": 800}])
    text, hint = status(settle="", cycle=cycle, working_dates=calendar, holidays=holidays,
                        quantity=800, now=datetime(2026, 11, 9, 14, tzinfo=VN_TZ))
    assert expected in text and "13:00" not in text + hint
    assert "BÁN ĐƯỢC 0 CP" in text


def test_estimated_t2_does_not_use_order_creation_time_or_incomplete_fills():
    for fills in ([], [{"quantity": 100, "at": 0}], [{"quantity": 200, "at": "invalid"}],
                  [{"quantity": 200, "at": 0}]):
        cycle = TradeCycle("T", "MSN", execution_mode="REAL", entry_quantity=200, open_quantity=200,
                           buy_fills=fills)
        text, hint = status(settle="", cycle=cycle)
        assert "Chưa có lịch về" in text and "DỰ KIẾN" not in text
    text, _ = status(settle="2026-10-20", cycle=cycle)
    assert "DỰ KIẾN 20/10" in text


@pytest.mark.parametrize("details,unverified,expected", [
    ({"normal_atr_pct": 0}, False, "Chờ ATR14 từ nến ngày đã đóng"),
    ({"normal_atr_pct": 2.32, "normal_mfe_pct": .42, "normal_activation_mfe_pct": 1.276}, False, "Chưa START"),
    ({"normal_atr_pct": 2.32}, True, "cần đo lại MAE/MFE"),
])
def test_protection_replaces_generic_wait_with_the_specific_missing_condition(details, unverified, expected):
    # Keep the quote below START; a quote ahead of saved MFE has its own case.
    text, _ = status(price=22.7, decision={"details": details}, history_untrusted=unverified)
    assert expected in text and "CHỜ DỮ LIỆU" not in text


@pytest.mark.parametrize("paused", [True, False])
def test_a_signal_without_a_sell_request_never_claims_sent_or_filled(paused):
    details = {"normal_trigger_price": 23.046, "protection_stage": "DYN", "normal_mfe_pct": 2.43}
    text, hint = status(decision={"details": details}, normal_state="DYN", paused=paused,
                        protect_mode="ALERT" if paused else "AUTO")
    assert "chưa tạo SELL" in text and "Đã chạm 23,046" in text
    assert "đã gửi" not in text and "đã khớp" not in text
    assert ("TỰ BÁN TẠM DỪNG" in text) is paused


def test_real_pending_sell_shows_progress_instead_of_a_signal_only_status():
    order = OrderIntent("partial", "HDB", "SELL", 400, "LO", action="CLOSE",
                        execution_mode="REAL", status="PARTIAL", filled_quantity=100)
    before = order.to_dict()
    text, hint = status(sellable=400, pending_close=order)
    assert "Khớp 100/400 CP" in text and "SELL đang khớp một phần" in text
    assert "Chưa có yêu cầu SELL" not in hint and order.to_dict() == before


def test_stt_parent_numbers_and_rules_follow_scroll_without_changing_selection_or_orders(ui_root):
    top = ctk.CTkToplevel(ui_root)
    top.transient("")
    top.geometry("1150x270")
    first, second = TradeCycle("A", "HDB", execution_mode="REAL"), TradeCycle("B", "MSN", execution_mode="REAL")
    for cycle in (first, second):
        cycle.record_buy_fill(100, 23)
    rows = [{"symbol": cycle.symbol, "tradeId": cycle.id, "openQuantity": 100, "tradeQuantity": 0,
             "costPrice": 23, "marketPrice": 23.1} for cycle in (first, second)]
    order = OrderIntent("child", "HDB", "BUY", 100, "LO", execution_mode="REAL", trade_id=first.id, limit_price=23)
    app, tree = table_subject(top, positions=rows, cycles=[first, second], items=[order])
    tree.pack(fill="both", expand=True)
    before = first.to_dict(), second.to_dict(), order.to_dict()
    try:
        app._render_tables({})
        roots = tree.get_children()
        assert tree["displaycolumns"][0] == "STT"
        assert [tree.set(iid, "STT") for iid in roots] == ["1", "2"]
        assert tree.set("LOCAL:child", "STT") == "1.1"
        tree.selection_set(roots[0])
        top.deiconify()
        top.update()
        cells = tree._viking_table_cells
        cells.draw()
        top.update_idletasks()
        order_text, fee_text = cells.text_items[roots[0], "Order"], cells.text_items[roots[0], "CostInfo"]
        assert cells.canvas.coords(order_text)[1] == cells.canvas.coords(fee_text)[1]
        assert cells.canvas.itemcget(order_text, "anchor") == cells.canvas.itemcget(fee_text, "anchor") == "nw"
        assert RUNNING_WIDTHS["Status"] > max(value for key, value in RUNNING_WIDTHS.items() if key != "Status")
        x, y, *_ = tree.bbox(roots[0], "CostInfo")
        cells.forward(SimpleNamespace(x=x - cells.canvas.winfo_x() + 5, y=y - cells.canvas.winfo_y() + 5, state=0),
                      "<Button-1>", cells.canvas)
        assert tree.selection() == (roots[0],)
        for fraction in (0., .35):
            tree.xview_moveto(fraction)
            top.update_idletasks()
            cells.draw()
            for column, rule in cells.rules.items():
                x, _, width, _ = tree.bbox(roots[0], column)
                coordinates = cells.canvas.coords(rule)
                assert coordinates[0] + cells.canvas.winfo_x() == x + width - 1
                assert coordinates[3] + cells.canvas.winfo_y() == tree.winfo_height()
        rows.reverse()
        app.snapshots["REAL"] = ({}, rows, [])
        app._render_tables({})
        assert tree.selection() == (roots[0],)
        assert tree.set(roots[0], "STT") == "2" and tree.set("LOCAL:child", "STT") == "2.1"
        assert (first.to_dict(), second.to_dict(), order.to_dict()) == before
    finally:
        top.destroy()
