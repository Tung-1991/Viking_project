"""Offline signal -> Priority -> queue -> fill -> holdings/history/notice audit.

Broker responses below are synthetic; they are not evidence of a DNSE snapshot.
"""
from dataclasses import asdict
from datetime import datetime
from types import SimpleNamespace

import pytest

from support.tests.ui.test_demo_order_display import table_subject
from support.tests.portfolio.test_manual_priority_capital import app_at
from support.tests.portfolio.test_priority_first_come import CAPS
from support.tests.signals.test_session_ema_cross import daily_bars, parameters, rule_context
from support.tests.signals.test_va_scan_cycle import marks, observe
from viking_v2.connections.telegram import SignalTelegramService
from viking_v2.dashboard.trade_history import history_groups
from viking_v2.models import BrokerOrderResult, OrderIntent
from viking_v2.rules.business import StaticRule
from viking_v2.rules.planner import StrategyOrderPlanner
from viking_v2.rules.state import RuleStateStore
from viking_v2.services.position_notifications import closed_sale_context
from viking_v2.trading.market import VN_TZ
from viking_v2.trading.portfolio import PortfolioContextBuilder


@pytest.mark.parametrize("book", ["REAL", "PAPER"])
def test_hdb_signal_capital_fills_and_daily_history_agree_with_closed_notice(tmp_path, monkeypatch, ui_root, book):
    at = [datetime(2026, 10, 13, 14, 5, tzinfo=VN_TZ)]
    monkeypatch.setattr("time.time", lambda: at[0].timestamp())
    app = app_at(tmp_path, mode=book)
    app.settings.priority_total_capital = 50_000_000
    app.settings.priority_allocations = CAPS
    app.settings.rule_parameters["max_positions"] = 4
    state = app.rule_state
    row = observe({}, False, at[0].replace(day=12, hour=9))
    row = observe(row, True, at[0].replace(hour=10))
    state.save_session_cross("HDB", book, row)
    checks = PortfolioContextBuilder(app.queue, app.trade_state, state, lambda: .0012).build(
        "HDB", execution_mode=book,
        balance={"equity": 50_000_000, "availableCash": 41_008_527}, positions=[],
        tick={"symbol": "HDB", "ask": 22.65, "ceiling_price": 22.65},
        exposure=1, max_positions=4, priority_symbols=list(CAPS), priority_capital_enabled=True,
        priority_total_capital=50_000_000, priority_allocations=CAPS, no_compound_enabled=False,
    )
    assert checks["order_budget"] * 1.0012 == pytest.approx(15_000_000)
    context = rule_context(daily_bars(at[0], 22.65), marks(), row)
    context.update(symbol="HDB", observation_time=at[0].isoformat())
    decision = StaticRule(parameters()).evaluate(context, checks)
    assert decision.action == "BUY"
    planner = StrategyOrderPlanner(app.queue, app.trade_state, state)
    buy = planner.plan(decision, execution_mode=book, execution_style="LO_LOCAL",
                       tick={"ask": 22.65}, portfolio=checks, candle_key=row["cross_id"]).intent
    assert buy and buy.quantity == 600
    assert not state.session_cross("HDB", book).get("used")
    messages = []
    telegram = SignalTelegramService(SimpleNamespace(send_message=lambda _, text: messages.append(text)),
                                      chat_id="offline")

    def post(intent, status, filled, price):
        # Exercise the durable broker-result path; never call place_order().
        app.execution.database.put_result("audit:" + intent.id, {
            "intent": intent.to_dict(), "submitted": intent.quantity,
            "result": asdict(BrokerOrderResult(True, status, order_id=intent.id, raw={
                "price_unit": "VND", "fillQuantity": filled, "averagePrice": price,
                "leaveQuantity": intent.quantity - filled})),
        })
        app.execution.recover_results()

    def reconcile(intent, status, filled, price):
        app.execution.database.put_result(f"audit:{intent.id}:{status}:{filled}", {
            "kind": "reconcile", "intent": intent.to_dict(), "broker": {
                "orderId": intent.id, "symbol": "HDB", "orderStatus": status,
                "price_unit": "VND", "quantity": intent.quantity, "fillQuantity": filled,
                "averagePrice": price, "orderType": "LO", "price": price},
        })
        app.execution.recover_results()

    post(buy, "WORKING", 0, 0)
    queued = app.queue.get(buy.id)
    assert telegram.notify_buy_progress(queued, observed_at=at[0].timestamp())
    assert "CHỜ KHỚP" in messages[-1] and "KHỚP 0/600 CP" in messages[-1]
    assert not state.session_cross("HDB", book).get("used")
    reconcile(queued, "PARTIAL", 200, 22_650)
    first = state.session_cross("HDB", book)
    assert first["used_phase"] == "FILLED" and first["used_order_id"] == buy.id
    reconcile(app.queue.get(buy.id), "FILLED", 600, 22_650)
    reconcile(app.queue.get(buy.id), "FILLED", 600, 22_650)
    assert state.session_cross("HDB", book)["used_at"] == first["used_at"]
    assert telegram.notify_buy_progress(app.queue.get(buy.id), observed_at=at[0].timestamp())
    assert "@22,650đ" in messages[-1] and "600/600" in messages[-1]
    assert app.trade_state.get(buy.trade_id).entry_quantity == 600

    for minute in (5, 6):
        at[0] = at[0].replace(day=14, minute=minute)
        sell = app.queue.add(OrderIntent.create("HDB", "SELL", 100, "LO", limit_price=23.15,
            execution_mode=book, source="MANUAL", trade_id=buy.trade_id, reason="MANUAL_SELL"))
        post(sell, "FILLED", 100, 23_150)
    cycle = app.trade_state.get(buy.trade_id)
    assert cycle.open_quantity == 400 and cycle.net_pnl == pytest.approx(100_000)
    position = dict(symbol="HDB", tradeId=cycle.id, openQuantity=400, tradeQuantity=400,
                    costPrice=22650, marketPrice=22050, price_unit="VND")
    view, tree = table_subject(ui_root, book, positions=[position], cycles=[cycle])
    view.rule_state = SimpleNamespace(position_metrics=lambda *_: {})
    try:
        view._render_tables({})
        item, = tree.get_children()
        assert "-240,000đ" in tree.set(item, "PnL_MAE_MFE")
        assert "TRƯỚC PHÍ" in tree.set(item, "PnL_MAE_MFE")
    finally:
        tree.destroy()

    at[0] = at[0].replace(day=16, minute=7)
    last = app.queue.add(OrderIntent.create("HDB", "SELL", 400, "LO", limit_price=22.05,
        execution_mode=book, source="MANUAL", trade_id=buy.trade_id, reason="MANUAL_SELL"))
    post(last, "FILLED", 400, 22_050)
    app.execution.recover_results()
    closed = app.trade_state.get(buy.trade_id)
    assert closed.status == "CLOSED" and closed.open_quantity == 0
    assert closed.net_pnl == pytest.approx(-140_000) and closed.sold_quantity == 600
    last_context = closed_sale_context(closed, app.queue.get(last.id))
    assert last_context == dict(quantity=400, previous_quantity=200, price=22.05, previous_price=23.15)
    assert telegram.notify_closed(cycle=closed, reason=last.reason, closing_sale=last_context)
    assert "TRƯỚC 200 CP @23,150đ" in messages[-1]
    assert "CUỐI 400 CP @22,050đ" in messages[-1]
    assert "ĐÓNG 600/600 CP" in messages[-1] and "-140,000đ" in messages[-1]
    if book == "REAL":
        assert "CHỜ DNSE" in messages[-1] and "ròng" not in messages[-1]

    journal = app.execution.csv_journal.read_all()
    groups = history_groups(journal, [], [closed], book, intents=app.queue.list_all())
    pending = " *" if book == "REAL" else ""
    assert any(day["values"][7] == "100,000" + pending for day in groups)
    assert groups[0]["values"][7] == "-240,000" + pending
    assert "16/10/2026" in groups[0]["label"]
    assert sum(event["pnl"] or 0 for day in groups for trade in day["trades"]
               for event in trade["events"]) == pytest.approx(-140_000)
    assert RuleStateStore(state.store.path).session_cross("HDB", book)["used_side"] == "SELL"
    assert not app.real.sent and not app.paper.sent
