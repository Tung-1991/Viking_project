"""Priority caps are maxima; unfunded future entries cannot starve today's BUY."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from support.tests.portfolio.test_manual_priority_capital import app_at, ticket
from viking_v2.backtest.engine import _priority_budget
from viking_v2.models import OrderIntent, StrategyDecision
from viking_v2.rules.planner import StrategyOrderPlanner
from viking_v2.trading.portfolio import PortfolioContextBuilder, size_buy_order


CAPS = {symbol: dict(limit_vnd=limit * 1_000_000, use_pct=100, max_orders=1)
        for symbol, limit in (("MSN", 16), ("CTS", 12), ("HDB", 15), ("IDC", 7))}


def setup(tmp_path, mode, cash=41_008_527):
    app = app_at(tmp_path, cash=cash, mode=mode)
    app.settings.priority_total_capital = 50_000_000
    app.settings.priority_allocations = deepcopy(CAPS)
    builder = PortfolioContextBuilder(app.queue, app.trade_state, app.rule_state, lambda: .001)

    def checks(symbol, **changes):
        broker = app.real if mode == "REAL" else app.paper
        options = dict(execution_mode=mode, balance={**broker.get_balance(), "equity": 50_000_000},
                       positions=broker.get_positions(), tick={"symbol": symbol, "ask": 10, "ceiling_price": 10},
                       exposure=1, max_positions=4, priority_symbols=list(CAPS), priority_capital_enabled=True,
                       priority_total_capital=app.settings.priority_total_capital,
                       priority_allocations=app.settings.priority_allocations,
                       no_compound_enabled=False, budget_only=True)
        options.update(changes)
        return builder.build(symbol, **options)

    return app, checks


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("symbol", CAPS)
def test_first_entry_gets_own_full_cap_with_only_41m_cash(tmp_path, mode, symbol):
    app, checks = setup(tmp_path, mode)
    before = deepcopy((app.settings.to_dict(), app.queue._read(), app.trade_state._read()))
    result = checks(symbol)
    assert result["order_budget"] * 1.001 == pytest.approx(CAPS[symbol]["limit_vnd"])
    assert result["priority_capital"]["reserved_cash"] == 0
    assert result["priority_capital"]["first_come"] is True
    assert (app.settings.to_dict(), app.queue._read(), app.trade_state._read()) == before
    if symbol == "HDB":
        assert size_buy_order(budget_vnd=result["order_budget"], price_board=24.35).quantity == 600


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_successive_actual_offline_fills_leave_late_codes_less_cash(tmp_path, mode):
    app, checks = setup(tmp_path, mode)
    broker = app.real if mode == "REAL" else app.paper
    quantities = []
    for symbol in ("HDB", "CTS", "MSN", "IDC"):
        result = checks(symbol)
        quantity = size_buy_order(budget_vnd=result["order_budget"], price_board=10).quantity
        quantities.append(quantity)
        if not quantity:
            continue
        before_cash = broker.cash
        intent = app.execution.submit(ticket(symbol, quantity, price=10, mode=mode), phase="OPEN")
        assert intent.status == "FILLED", intent.result
        assert app.trade_state.get(intent.trade_id).open_quantity == quantity
        assert quantity * 10_000 * 1.001 <= min(CAPS[symbol]["limit_vnd"], before_cash)
        assert broker.cash == pytest.approx(before_cash - quantity * 10_000 * 1.001)
    assert quantities == [1400, 1100, 1500, 0]
    assert 0 <= broker.cash < 1_001_000
    assert len(broker.sent) == 3
    assert not checks("HDB")["order_budget"] > (15_000_000 - 14_014_000) / 1.001 + .01


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_queued_cash_is_reserved_but_accepted_broker_cash_is_not_subtracted_twice(tmp_path, mode):
    app, checks = setup(tmp_path, mode, cash=16_000_000)
    order = app.queue.add(OrderIntent.create("HDB", "BUY", 1400, "LO", limit_price=10,
                                            execution_mode=mode, source="BOT"))
    local = checks("CTS")
    assert local["pending_buy_cash"] == pytest.approx(14_014_000)
    assert local["order_budget"] * 1.001 == pytest.approx(1_986_000)
    app.queue._update(order.id, status="WORKING", broker_order_id="OFFLINE-ACCEPTED", handed_off_at=1)
    broker = app.real if mode == "REAL" else app.paper
    broker.cash -= 14_014_000
    accepted = checks("CTS")
    assert accepted["pending_buy_cash"] == 0
    assert accepted["order_budget"] == pytest.approx(local["order_budget"])
    other = "PAPER" if mode == "REAL" else "REAL"
    isolated = checks("CTS", execution_mode=other, balance={"equity": 50_000_000, "availableCash": 16_000_000})
    assert isolated["order_budget"] * 1.001 == pytest.approx(12_000_000)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_first_come_preserves_explicit_savings_p1_and_nonpriority_pool(tmp_path, mode):
    app, checks = setup(tmp_path, mode)
    app.settings.priority_allocations = {key: {**row, "use_pct": 50} for key, row in CAPS.items()}
    result = checks("HDB")
    assert result["priority_capital"]["reserved_cash"] == 25_000_000
    assert result["order_budget"] * 1.001 == pytest.approx(7_500_000)
    assert checks("HDB", exposure=.1)["order_budget"] == 5_000_000
    assert checks("FPT")["order_budget"] == 0
    app.settings.priority_allocations = deepcopy(CAPS)
    app.settings.priority_total_capital = 60_000_000
    result = checks("HDB", balance={"equity": 50_000_000, "availableCash": 20_000_000})
    assert result["priority_capital"]["reserved_cash"] == 10_000_000
    assert result["order_budget"] * 1.001 == pytest.approx(10_000_000)


def test_backtest_uses_same_first_come_caps_and_explicit_savings(tmp_path):
    app, checks = setup(tmp_path, "PAPER")
    settings = SimpleNamespace(priority_capital_enabled=True, priority_symbols=list(CAPS),
                               priority_allocations=deepcopy(CAPS), priority_total_capital=50_000_000,
                               buy_fee_rate=.001)
    for symbol in CAPS:
        budget, room = _priority_budget(settings, symbol, {}, 1, 50_000_000, 41_008_527)
        assert budget == pytest.approx(checks(symbol)["order_budget"]) and room == budget


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_actual_bot_planner_gets_hdb_full_cap_and_reserves_cash_for_next_cts(tmp_path, mode):
    app, checks = setup(tmp_path, mode)
    planner = StrategyOrderPlanner(app.queue, app.trade_state, app.rule_state)
    first = checks("HDB", tick={"symbol": "HDB", "ask": 22.85, "ceiling_price": 24.35})
    decision = StrategyDecision("BUY", "HDB", "BUY_SIGNAL", signal="BUY", details={"entry_checks": first})
    result = planner.plan(decision, execution_mode=mode, execution_style="MARKET",
                          tick={"symbol": "HDB", "ask": 22.85}, portfolio=first, candle_key="OFFLINE-HDB")
    assert result.intent and result.intent.quantity == 600
    assert result.intent.details["reservation_price"] == 24.35
    second = checks("CTS")
    assert second["pending_buy_cash"] == pytest.approx(600 * 24350 * 1.001)
    assert second["order_budget"] * 1.001 == pytest.approx(12_000_000)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("entry_price,exit_price", [(34.5, 20), (34.5, 35.7), (34.5, 90), (70, 90)])
def test_fixed_cap_does_not_follow_closed_fill_ledger_or_compound_profit(tmp_path, mode, entry_price, exit_price):
    app, checks = setup(tmp_path, mode, cash=41_049_016)
    previous = app.trade_state.create("IDC", mode, source="BOT")
    app.trade_state.record_buy_fill(previous.id, 100, entry_price)
    app.trade_state.record_sell_fill(previous.id, 100, exit_price)
    ledger_before = deepcopy(app.trade_state._read())
    assert app.trade_state.capital_available("IDC", mode, 7_000_000) <= entry_price * 100_000

    result = checks("IDC", no_compound_enabled=True, tick={"symbol": "IDC", "price": 36,
                    "ask": 36, "ceiling_price": 39.6}, fee_rate=.0012)
    assert result["order_budget"] * 1.0012 == pytest.approx(7_000_000)
    assert not result["no_compound_limited"]
    sizing = size_buy_order(budget_vnd=result["order_budget"], price_board=39.6,
                           available_cash=result["available_cash"], buy_fee_rate=.0012)
    assert sizing.quantity == 100
    assert app.trade_state._read() == ledger_before  # No migration/reset of the financial ledger.
    quote = {"symbol": "IDC", "price": 36, "ask": 36, "ceiling_price": 39.6}
    app._fee_rates = {("IDC", "BUY"): .0012}
    preview = app._preview_entry_checks("IDC", {"ticks": {"IDC": quote}})
    assert preview["order_budget"] * (1 + preview["buy_fee_rate"]) == pytest.approx(7_000_000)
    assert size_buy_order(budget_vnd=preview["order_budget"], price_board=39.6).quantity == 100
    decision = StrategyDecision("BUY", "IDC", "BUY_SIGNAL", signal="BUY", details={"entry_checks": result})
    planned = StrategyOrderPlanner(app.queue, app.trade_state, app.rule_state).plan(
        decision, execution_mode=mode, execution_style="MARKET", tick=quote,
        portfolio=result, candle_key="NEW-CROSS-AFTER-SELL")
    assert planned.intent and planned.intent.quantity == 100
    app.real.get_secdef = lambda _symbol: {"ceilingPrice": 39.6}
    assert app._check_bot_entry_limits(planned.intent, {**quote, "buy_fee_rate": .0012},
        balance={"equity": 50_000_000, "availableCash": 41_049_016}, positions=[]) == ""


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("changes,expected", [
    ({"balance": {"equity": 50_000_000, "availableCash": 2_000_000}}, 2_000_000),
    ({"exposure": .04}, 2_002_000),  # P1 caps stock notional; the fee is separate.
    ({"limit": 2_000_000}, 2_000_000),
    ({"limit": 10_000_000, "total": 53_000_000}, 10_000_000),
    ({"use_pct": 50}, 3_500_000),
])
def test_fixed_cap_without_old_fill_limit_keeps_cash_p1_and_configured_limits(tmp_path, mode, changes, expected):
    app, checks = setup(tmp_path, mode)
    previous = app.trade_state.create("IDC", mode, source="BOT")
    app.trade_state.record_buy_fill(previous.id, 100, 10)
    app.trade_state.record_sell_fill(previous.id, 100, 12)
    options = dict(changes)
    allocation = app.settings.priority_allocations["IDC"]
    allocation["limit_vnd"] = options.pop("limit", allocation["limit_vnd"])
    allocation["use_pct"] = options.pop("use_pct", allocation["use_pct"])
    app.settings.priority_total_capital = options.pop("total", app.settings.priority_total_capital)
    result = checks("IDC", no_compound_enabled=True, **options)
    assert result["order_budget"] * 1.001 == pytest.approx(expected)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_fixed_cap_still_subtracts_open_capital_and_pending_buys(tmp_path, mode):
    app, checks = setup(tmp_path, mode)
    old = app.trade_state.create("IDC", mode, source="BOT")
    app.trade_state.record_buy_fill(old.id, 100, 10)
    app.trade_state.record_sell_fill(old.id, 100, 12)
    current = app.trade_state.create("IDC", mode, source="BOT")
    app.trade_state.record_buy_fill(current.id, 100, 10, order_id="first-entry")
    app.settings.priority_allocations["IDC"].update(use_pct=50, max_orders=2)
    rows = [{"symbol": "IDC", "openQuantity": 100, "tradeQuantity": 100,
             "costPrice": 10, "marketPrice": 10}]
    result = checks("IDC", no_compound_enabled=True, positions=rows)
    assert result["entry_orders_used"] == 1 and result["entry_orders_available"]
    assert result["order_budget"] * 1.001 == pytest.approx(3_500_000)
    app.queue.add(OrderIntent.create("IDC", "BUY", 300, "LO", limit_price=10,
                                    execution_mode=mode, source="BOT", trade_id=current.id))
    result = checks("IDC", no_compound_enabled=True, positions=rows)
    assert result["entry_orders_used"] == 2 and not result["entry_orders_available"]
    assert result["order_budget"] * 1.001 == pytest.approx(7_000_000 - 4_000_000 * 1.001)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("private_cap_for_other_symbol", [False, True])
def test_no_compound_ledger_still_applies_without_a_fixed_priority_cap(tmp_path, mode, private_cap_for_other_symbol):
    app, checks = setup(tmp_path, mode)
    previous = app.trade_state.create("HDB", mode, source="BOT")
    app.trade_state.record_buy_fill(previous.id, 1000, 10)
    app.trade_state.record_sell_fill(previous.id, 1000, 9)
    options = (dict(priority_capital_enabled=True, priority_symbols=["IDC"],
                    priority_total_capital=7_000_000, priority_allocations={"IDC": CAPS["IDC"]})
               if private_cap_for_other_symbol else dict(priority_capital_enabled=False, priority_symbols=[]))
    result = checks("HDB", no_compound_enabled=True, **options)
    assert result["no_compound_limited"]
    assert result["order_budget"] == 9_000_000
