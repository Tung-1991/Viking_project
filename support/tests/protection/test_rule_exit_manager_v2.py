from __future__ import annotations

import json
import math
import pytest

import viking_v2.rules.business as static_rule_module
from viking_v2.models import OrderIntent, StrategyDecision
from viking_v2.trading.orders import OrderQueue
from viking_v2.trading.portfolio import PortfolioContextBuilder
from viking_v2.rules.state import RuleStateStore
from viking_v2.rules.planner import StrategyOrderPlanner
from viking_v2.rules.business import StaticRule, StaticRuleParameters
from viking_v2.trading.state import TradeStateStore


def _bars(close: float = 104.0) -> list[dict[str, float | bool]]:
    return [
        {
            "open": close,
            "high": close + 1,
            "low": close - 1,
            "close": close,
            "volume": 1_000_000,
            "closed": True,
        }
        for _ in range(24)
    ]


def test_order_intent_roundtrip_keeps_manual_em_and_stop_loss(tmp_path):
    queue = OrderQueue(tmp_path / "orders.json")
    intent = OrderIntent.create(
        "fpt",
        "BUY",
        100,
        "MARKET",
        trade_id="T1",
        em_modes=["NORMAL", "REMOVED", "NORMAL", "INVALID"],
        sl_mode="PERCENT",
        sl_value=-4.25,
    )
    queue.add(intent)

    restored = OrderQueue(tmp_path / "orders.json").get(intent.id)
    assert restored is not None
    assert restored.trade_id == "T1"
    assert restored.em_modes == ["NORMAL"]
    assert restored.sl_mode == "PERCENT"
    assert restored.sl_value == -4.25


def test_old_trade_json_is_safe_and_defaults_to_unmanaged(tmp_path):
    path = tmp_path / "trades.json"
    path.write_text(
        json.dumps(
            {
                "cycles": [{"id": "OLD", "symbol": "FPT", "status": "OPEN"}],
                "loss_streaks": {},
            }
        ),
        encoding="utf-8",
    )
    cycle = TradeStateStore(path).get("OLD")
    assert cycle is not None
    assert cycle.em_modes == []
    assert cycle.sl_mode == "DEFAULT"


def test_management_is_per_trade_and_persists(tmp_path):
    path = tmp_path / "trades.json"
    store = TradeStateStore(path)
    first = store.create("FPT", "PAPER", trade_id="A")
    store.create("VNM", "PAPER", trade_id="B")

    updated = store.update_management(
        first.id,
        em_modes=["NORMAL", "IND_EXIT"],
        sl_mode="PRICE",
        sl_value=92.5,
    )
    assert updated is not None
    assert TradeStateStore(path).get("A").em_modes == ["NORMAL", "IND_EXIT"]
    assert TradeStateStore(path).get("A").sl_value == 92.5
    assert TradeStateStore(path).get("B").em_modes == []


def test_no_hidden_global_exit_switch_can_sell_an_unmanaged_trade():
    params = StaticRuleParameters()
    decision = StaticRule(params).evaluate(
        {"symbol": "FPT", "bars": _bars(), "confirmed_market_state": "UPTREND"},
        {
            "position": {
                "quantity": 900,
                "avg_price": 100,
                "current_price": 104,
                "peak_profit_pct": 8,
                "highest_close": 120,
                "em_modes": [],
            }
        },
    )
    assert decision.action == "WAIT"
    assert decision.scope == "POSITION_MANAGEMENT"


def test_protect_evaluation_sells_configured_fraction_and_marks_one_event():
    decision = StaticRule().evaluate(
        {"symbol": "FPT", "bars": _bars(114), "confirmed_market_state": "UPTREND"},
        {
            "position": {
                "quantity": 900,
                "avg_price": 100,
                "current_price": 114,
                "peak_profit_pct": 21,
                "normal_armed": True,
                "em_modes": ["NORMAL"],
            }
        },
    )
    assert decision.details["triggered_events"] == ["NORMAL_PROTECTION"]
    assert math.isclose(decision.quantity_fraction, 0.33)


def test_global_exit_parameters_apply_immediately_without_trade_snapshot():
    context = {"symbol": "FPT", "bars": _bars(), "confirmed_market_state": "UPTREND"}
    # ARM lags the peak profit by 2 points: +7.2% -> +5.2%.
    def at(price: float) -> dict:
        return {"position": {
            "quantity": 900, "avg_price": 100, "current_price": price,
            "peak_profit_pct": 7.2, "normal_armed": True, "em_modes": ["NORMAL"],
        }}

    rule = StaticRule(StaticRuleParameters(
        normal_arm_pct=7, normal_giveback_pct=2, normal_dynamic_enabled=False,
    ))
    assert rule.evaluate(context, at(105.3)).action == "WAIT"
    assert rule.evaluate(context, at(105.2)).action == "SELL"
    assert rule.evaluate(context, at(105.0)).action == "SELL"
    # Raising the arm threshold above the peak disarms NORMAL entirely.
    assert StaticRule(StaticRuleParameters(
        normal_arm_pct=9, normal_giveback_pct=2, normal_dynamic_enabled=False,
    )).evaluate(context, at(103.5)).action == "WAIT"


def test_custom_percent_and_price_stop_loss_have_priority():
    context = {"symbol": "FPT", "bars": _bars(98), "confirmed_market_state": "UPTREND"}
    percent = StaticRule().evaluate(
        context,
        {"position": {"quantity": 100, "avg_price": 100, "current_price": 97.4, "sl_mode": "PERCENT", "sl_value": -2.5}},
    )
    price = StaticRule().evaluate(
        context,
        {"position": {"quantity": 100, "avg_price": 100, "current_price": 95, "sl_mode": "PRICE", "sl_value": 96}},
    )
    assert percent.event == price.event == "STOP_LOSS"
    assert percent.scope == price.scope == "POSITION_MANAGEMENT"


def test_manual_take_profit_beats_the_global_percentage_and_loses_to_stop_loss():
    """A target typed onto the position is an instruction, not a suggestion."""
    context = {"symbol": "FPT", "bars": _bars(98), "confirmed_market_state": "UPTREND"}

    def at(price, **position):
        return {"position": {"quantity": 100, "avg_price": 100, "current_price": price, **position}}

    rule = StaticRule(StaticRuleParameters(take_profit_pct=7.0))
    # No target typed and no TP tactic: the position simply runs.
    assert rule.evaluate(context, at(110)).action == "WAIT"
    # The tactic alone sells at the global percentage.
    assert rule.evaluate(context, at(110, em_modes=["TP"])).event == "TAKE_PROFIT"
    # A typed target replaces that percentage in both directions.
    assert rule.evaluate(context, at(105, tp_mode="PRICE", tp_value=104)).event == "TAKE_PROFIT"
    assert rule.evaluate(context, at(110, tp_mode="PRICE", tp_value=125, em_modes=["TP"])).action == "WAIT"
    assert rule.evaluate(context, at(116, tp_mode="PERCENT", tp_value=15)).event == "TAKE_PROFIT"
    assert rule.evaluate(context, at(110, tp_mode="PERCENT", tp_value=15, em_modes=["TP"])).action == "WAIT"
    # Stop loss still outranks any target.
    assert rule.evaluate(context, at(95, tp_mode="PRICE", tp_value=104)).event == "STOP_LOSS"


def _tp_book(tmp_path, monkeypatch, *, mode="REAL", pct=35):
    from support.tests.protection.test_protection_repeat_v2 import book
    broker, queue, trades, rules, execution, _ = book(tmp_path, monkeypatch, mode=mode)
    cycle = trades.get("T")
    cycle.em_modes = ["TP", "NORMAL", "IND_EXIT"]
    cycle.sl_enabled = True
    trades.save(cycle)
    rule = StaticRule(StaticRuleParameters(take_profit_pct=9, take_profit_sell_pct=pct,
        normal_sell_pct=35, normal_arm_pct=4.5, normal_giveback_pct=2.8,
        normal_retention_until_pct=4.5, normal_dynamic_enabled=False,
        sell_signal_use_rsi=False, indicator_exit_policy="AUTO"))
    current = {}
    execution.sell_decision_provider = lambda *_: current.get("decision")

    def sample(price, *, e=False, send=True):
        broker.quote.update(price=price, bid=price, ask=price)
        cycle = trades.get("T")
        metrics = rules.update_position_metrics("FAKE", "T", profit_pct=price - 100,
            market_price=price, entry_avg_price=100, normal_arm_pct=rule.params.normal_arm_pct)
        if metrics.get("peak_profit_pct", 0) >= rule.params.normal_arm_pct:
            rules.arm_normal("FAKE", "T")
            metrics = rules.position_metrics("FAKE", "T")
        portfolio = {"trade_id": "T", "position_quantity": cycle.open_quantity,
            "position": {"quantity": cycle.open_quantity, "entry_quantity": cycle.entry_quantity,
                "avg_price": 100, "current_price": price, "em_modes": cycle.em_modes,
                "exit_events": cycle.exit_events, "sl_enabled": True, "sellable": True,
                "managed_by_app": True, **metrics}}
        decision = rule.evaluate({"symbol": "FAKE", "signal_mode": "REALTIME",
            "previous_indicators": {"sell_ema_fast": 101, "sell_ema_slow": 100},
            "confirmed_market_state": "UPTREND", "indicator_snapshot": {
                "sell_ema_fast": 99 if e else 101, "sell_ema_slow": 100}}, portfolio)
        current["decision"] = decision
        if "indicator_exit_state" in decision.details:
            rules.save_indicator_exit_state("FAKE", "T", decision.details["indicator_exit_state"])
        plan = StrategyOrderPlanner(queue, trades, rules).plan(decision,
            execution_mode=mode, execution_style="MARKET", tick=broker.quote,
            portfolio=portfolio, candle_key="same-session")
        if send:
            execution.process_due(phase="OPEN", execution_mode=mode)
        return decision, plan

    sample.params = rule.params
    return broker, queue, trades, rules, execution, sample


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_tp_sells_once_then_arm_uses_original_peak_and_e_closes_remainder(tmp_path, monkeypatch, mode):
    broker, queue, trades, rules, execution, sample = _tp_book(tmp_path, monkeypatch, mode=mode)
    first, plan = sample(109)
    assert first.event == "TAKE_PROFIT" and plan.intent.quantity == 300
    assert first.details["sell_basis"] == "ORIGINAL"
    assert rules.position_metrics("FAKE", "T").get("normal_protection_count", 0) == 0
    assert TradeStateStore(tmp_path / "trades.json").get("T").exit_events == ["TAKE_PROFIT"]
    for price in (109, 112, 112):
        assert sample(price)[0].action == "WAIT"
    stale = StrategyOrderPlanner(queue, trades, rules).plan(first, execution_mode=mode,
        execution_style="MARKET", tick=broker.quote,
        portfolio={"trade_id": "T", "position_quantity": 700}, candle_key="stale")
    assert stale.intent is None and stale.reason == "TP_ALREADY_FILLED"
    assert "NORMAL_PROTECTION" in sample(109.2)[0].details["triggered_events"]
    assert sample(109.1, e=True)[0].event == "INDICATOR_EXIT"
    assert [item.quantity for item in broker.sent] == [300, 300, 400]
    assert trades.get("T").status == "CLOSED"


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("settled_price,event,quantity", [(109, "TAKE_PROFIT", 300), (110, "TAKE_PROFIT", 300),
    (108, "", 0), (105, "PRICE_PROTECTION", 300)])
def test_tp_recheck_after_t2_uses_current_price_or_yields_to_arm(
        tmp_path, monkeypatch, mode, settled_price, event, quantity):
    broker, queue, trades, rules, execution, sample = _tp_book(tmp_path, monkeypatch, mode=mode)
    available = [0]
    monkeypatch.setattr(broker, "get_positions", lambda **_: [{"symbol": "FAKE",
        "openQuantity": broker.quantity, "tradeQuantity": available[0]}])
    _, first = sample(109)
    assert queue.get(first.intent.id).status == "WAITING_SETTLEMENT" and not broker.sent
    assert not trades.get("T").exit_events
    available[0] = 1000
    decision, _ = sample(settled_price)
    assert decision.event == event
    assert [item.quantity for item in broker.sent] == ([quantity] if quantity else [])
    if settled_price < 109:
        assert queue.get(first.intent.id).status == "CANCELLED"
        assert "TAKE_PROFIT" not in trades.get("T").exit_events
    if settled_price == 108:
        assert sample(109)[0].event == "TAKE_PROFIT"
        assert [item.quantity for item in broker.sent] == [300]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("e,price,event", [(True, 110, "INDICATOR_EXIT"), (False, 95, "STOP_LOSS")])
def test_full_exit_replaces_unsent_partial_tp_even_with_keep(tmp_path, monkeypatch, mode, e, price, event):
    broker, queue, trades, rules, execution, sample = _tp_book(tmp_path, monkeypatch, mode=mode)
    _, first = sample(109, send=False)
    queue._update(first.intent.id, sell_wait_policy="KEEP")
    decision, _ = sample(price, e=e)
    assert decision.event == event
    assert queue.get(first.intent.id).status == "CANCELLED"
    assert [item.quantity for item in broker.sent] == [1000]
    assert trades.get("T").status == "CLOSED"


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_tp_keep_retains_waiting_request_after_price_recovers_below_target(tmp_path, monkeypatch, mode):
    broker, queue, trades, rules, execution, sample = _tp_book(tmp_path, monkeypatch, mode=mode)
    _, first = sample(109, send=False)
    queue._update(first.intent.id, sell_wait_policy="KEEP")
    sample(108)
    assert queue.get(first.intent.id).status == "FILLED"
    assert [item.quantity for item in broker.sent] == [300]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_tp_partial_settlement_finishes_same_allocation_without_next_sale(tmp_path, monkeypatch, mode):
    broker, queue, trades, rules, execution, sample = _tp_book(tmp_path, monkeypatch, mode=mode)
    available = [100]
    monkeypatch.setattr(broker, "get_positions", lambda **_: [{"symbol": "FAKE",
        "openQuantity": broker.quantity, "tradeQuantity": available[0]}])
    _, first = sample(109)
    assert queue.get(first.intent.id).filled_quantity == 100
    assert queue.get(first.intent.id).status == "WAITING_SETTLEMENT"
    available[0] = 900
    sample(110)
    pending = queue.get(first.intent.id)
    assert [item.quantity for item in broker.sent] == [100, 200], (pending.status, pending.result, pending.remaining_quantity, pending.working_quantity)
    assert queue.get(first.intent.id).status == "FILLED"
    assert trades.get("T").open_quantity == 700
    assert sample(112)[0].action == "WAIT" and len(broker.sent) == 2


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_tp_recheck_catches_price_drop_after_slow_quote_io(tmp_path, monkeypatch, mode):
    broker, queue, trades, rules, execution, sample = _tp_book(tmp_path, monkeypatch, mode=mode)
    _, first = sample(109, send=False)
    broker.quote.update(price=105, bid=105, ask=105)
    execution.process_due(phase="OPEN", execution_mode=mode)
    assert not broker.sent and queue.get(first.intent.id).status == "CANCELLED"
    assert "TAKE_PROFIT" not in trades.get("T").exit_events


@pytest.mark.parametrize("pct", [0, -1, 101, float("nan"), float("inf")])
def test_invalid_tp_sell_percent_is_rejected(pct):
    with pytest.raises(ValueError):
        StaticRuleParameters(take_profit_sell_pct=pct)


def test_tp_sell_percent_roundtrips_and_old_settings_keep_full_exit():
    from viking_v2 import config
    from viking_v2.backtest.models import BacktestConfig
    assert config.AppSettings.from_dict({}).rule_parameters["take_profit_sell_pct"] == 100
    params = StaticRuleParameters(take_profit_sell_pct=35, normal_sell_pct=50,
        dynamic_sell_pct=25, indicator_exit_sell_pct=100).to_dict()
    restored = BacktestConfig.from_dict(BacktestConfig(["FPT"], "2026-10-13", "2026-10-13",
        rule_parameters=params).to_dict())
    assert StaticRuleParameters.from_dict(restored.rule_parameters).take_profit_sell_pct == 35
    assert [params[name] for name in ("normal_sell_pct", "dynamic_sell_pct", "indicator_exit_sell_pct")] == [50, 25, 100]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_e_sells_unreserved_remainder_while_tp_broker_order_is_partially_filled(tmp_path, monkeypatch, mode):
    from viking_v2.models import BrokerOrderResult
    broker, queue, trades, rules, execution, sample = _tp_book(tmp_path, monkeypatch, mode=mode)
    original = broker.place_order

    def partial(intent):
        broker.sent.append(intent)
        raw = {"orderId": "TP1", "orderStatus": "PartiallyFilled", "price_unit": "VND",
               "fillQuantity": 100, "averagePrice": 109000, "fee": 0, "tax": 0}
        broker.orders.append(raw)
        broker.quantity -= 100
        return BrokerOrderResult(True, "PartiallyFilled", order_id="TP1", raw=raw)

    monkeypatch.setattr(broker, "place_order", partial)
    _, first = sample(109)
    assert queue.get(first.intent.id).status == "PARTIAL"
    assert trades.get("T").exit_events == ["TAKE_PROFIT"]
    assert sample(110)[0].action == "WAIT" and len(broker.sent) == 1
    monkeypatch.setattr(broker, "place_order", original)
    assert sample(110, e=True)[0].event == "INDICATOR_EXIT"
    assert [item.quantity for item in broker.sent] == [300, 700]
    assert trades.get("T").open_quantity == 200
    broker.orders[0].update(orderStatus="Filled", fillQuantity=300)
    broker.quantity = 0
    execution.reconcile_working(mode)
    assert queue.get(first.intent.id).status == "FILLED"
    assert trades.get("T").sold_quantity == 1000 and trades.get("T").status == "CLOSED"


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_tp_partial_settlement_drop_cancels_only_unfilled_part_and_keeps_arm(tmp_path, monkeypatch, mode):
    broker, queue, trades, rules, execution, sample = _tp_book(tmp_path, monkeypatch, mode=mode)
    available = [100]
    monkeypatch.setattr(broker, "get_positions", lambda **_: [{"symbol": "FAKE",
        "openQuantity": broker.quantity, "tradeQuantity": available[0]}])
    _, first = sample(109)
    available[0] = 900
    sample(105)
    old = queue.get(first.intent.id)
    assert old.status == "CANCELLED" and old.filled_quantity == 100
    assert [item.quantity for item in broker.sent] == [100, 300]
    assert trades.get("T").open_quantity == 600


def test_whipsaw_switch_locks_entry_at_n_but_never_position_management(monkeypatch):
    monkeypatch.setattr(static_rule_module, "crossover_signal", lambda *_args, **_kwargs: "BUY")
    monkeypatch.setattr(static_rule_module, "crossover_count", lambda *_args: 3)
    context = {"symbol": "FPT", "bars": _bars(), "confirmed_market_state": "UPTREND"}
    portfolio = {"available_capital": 100_000_000, "open_positions": 0}

    assert StaticRule().evaluate(context, portfolio).reason == "WHIPSAW_LOCK"
    off = StaticRule(StaticRuleParameters(whipsaw_enabled=False)).evaluate(context, portfolio)
    assert off.action == "BUY"

    held = StaticRule().evaluate(
        context,
        {"position": {"quantity": 100, "avg_price": 100, "current_price": 100, "em_modes": []}},
    )
    assert held.scope == "POSITION_MANAGEMENT"
    assert held.reason == "HOLD_POSITION"


def test_non_compound_cap_is_real_paper_isolated_and_can_be_disabled(tmp_path):
    trades = TradeStateStore(tmp_path / "trades.json")
    cycle = trades.create("FPT", "PAPER", trade_id="LOSS")
    trades.record_buy_fill(cycle.id, 1_000, 100)
    trades.record_sell_fill(cycle.id, 1_000, 97)
    assert trades.capital_available("FPT", "PAPER", 120_000_000) == 97_000_000
    assert trades.capital_available("FPT", "REAL", 120_000_000) == 120_000_000

    builder = PortfolioContextBuilder(
        OrderQueue(tmp_path / "orders.json"),
        trades,
        RuleStateStore(tmp_path / "rule.json"),
    )
    common = dict(
        execution_mode="PAPER",
        balance={"equity": 600_000_000, "stock": {"availableCash": 600_000_000}},
        positions=[],
        tick={"price": 100},
        exposure=1.0,
        max_positions=5,
    )
    assert builder.build("FPT", **common, no_compound_enabled=True)["order_budget"] == 97_000_000
    assert builder.build("FPT", **common, no_compound_enabled=False)["order_budget"] == 120_000_000


def test_decision_scope_survives_json_roundtrip():
    decision = StrategyDecision(
        "SELL",
        "FPT",
        "STOP_LOSS",
        scope="POSITION_MANAGEMENT",
        quantity_fraction=1.0,
    )
    assert StrategyDecision.from_dict(decision.to_dict()).scope == "POSITION_MANAGEMENT"


def test_stop_loss_is_not_blocked_by_a_previously_seen_b_signal(tmp_path):
    queue = OrderQueue(tmp_path / "orders.json")
    state = RuleStateStore(tmp_path / "rule.json")
    trades = TradeStateStore(tmp_path / "trades.json")
    planner = StrategyOrderPlanner(queue, trades, state)
    assert state.claim_signal("FPT", "SELL", "2026-08-12")
    decision = StrategyDecision(
        "SELL",
        "FPT",
        "STOP_LOSS",
        event="STOP_LOSS",
        signal="SELL",
        scope="POSITION_MANAGEMENT",
        quantity_fraction=1.0,
    )
    result = planner.plan(
        decision,
        execution_mode="PAPER",
        execution_style="MARKET",
        tick={"price": 95, "bid": 95},
        portfolio={"trade_id": "T1", "position_quantity": 100},
        candle_key="2026-08-12",
    )
    assert result.intent is not None
    assert result.intent.source == "EM"
    assert result.intent.reason == "STOP_LOSS"
