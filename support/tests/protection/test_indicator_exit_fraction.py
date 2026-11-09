"""Partial E must not drain a trade while the same exit condition persists."""
import pytest

from support.tests.protection.test_protection_repeat_v2 import book
from support.tests.backtest.test_memory_protect_backtest_v2 import replay_book
from viking_v2 import config
from viking_v2.backtest.engine import _Position
from viking_v2.backtest.models import BacktestConfig
from viking_v2.rules.business import StaticRule, StaticRuleParameters
from viking_v2.rules.planner import StrategyOrderPlanner
from viking_v2.rules.state import RuleStateStore
from viking_v2.models import BrokerOrderResult


def e_book(tmp_path, monkeypatch, *, mode="REAL", pct=33, basis="REMAINING", repeat=True):
    broker, queue, trades, rules, execution, _ = book(tmp_path, monkeypatch, mode=mode)
    cycle = trades.get("T")
    cycle.em_modes = ["IND_EXIT"]
    trades.save(cycle)
    rule = StaticRule(StaticRuleParameters(indicator_exit_policy="AUTO", indicator_exit_sell_pct=pct,
                                         indicator_exit_sell_basis=basis, indicator_exit_repeat_enabled=repeat,
                                         sell_signal_use_rsi=False))
    current = {}
    execution.sell_decision_provider = lambda *_: current.get("decision")

    def sample(below=True, *, send=True):
        cycle = trades.get("T")
        broker.quote.update(price=99.5, bid=99.5, ask=99.5)
        portfolio = {"trade_id": "T", "position_quantity": cycle.open_quantity,
                     "position": {"quantity": cycle.open_quantity, "entry_quantity": 1000,
                                  "avg_price": 100, "current_price": 99.5, "sl_enabled": False,
                                  "em_modes": ["IND_EXIT"], **rules.position_metrics("FAKE", "T")}}
        decision = rule.evaluate({"symbol": "FAKE", "signal_mode": "REALTIME",
            "previous_indicators": {"sell_ema_fast": 101, "sell_ema_slow": 100},
            "confirmed_market_state": "UPTREND", "indicator_snapshot": {
                "sell_ema_fast": 99 if below else 101, "sell_ema_slow": 100}}, portfolio)
        current["decision"] = decision
        rules.save_indicator_exit_state("FAKE", "T", decision.details["indicator_exit_state"])
        planned = StrategyOrderPlanner(queue, trades, rules).plan(decision, execution_mode=mode,
            execution_style="MARKET", tick=broker.quote, portfolio=portfolio, candle_key="same-session")
        if send:
            execution.process_due(phase="OPEN", execution_mode=mode)
        return decision, planned
    sample.params = rule.params
    return broker, queue, trades, rules, execution, sample


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("pct,quantities", [(33, [300, 200]), (50, [500, 200])])
def test_e_partial_waits_for_recovery_and_new_condition_across_restart(tmp_path, monkeypatch, mode, pct, quantities):
    broker, queue, trades, rules, execution, sample = e_book(tmp_path, monkeypatch, mode=mode, pct=pct)
    first, _ = sample()
    assert first.quantity_fraction == pct / 100
    assert rules.position_metrics("FAKE", "T")["indicator_exit_state"]["filled_episode"] == 1
    for _ in range(3):
        assert sample()[0].action == "WAIT"
    restored = RuleStateStore(tmp_path / "rules.json")
    assert restored.position_metrics("FAKE", "T")["indicator_exit_state"]["filled_episode"] == 1
    # A stale SELL captured before the fill cannot create another order.
    stale = StrategyOrderPlanner(queue, trades, restored).plan(first, execution_mode=mode,
        execution_style="MARKET", tick=broker.quote, portfolio={"trade_id": "T", "position_quantity": 700},
        candle_key="another-candle")
    assert stale.intent is None and stale.reason == "E_SIGNAL_ALREADY_FILLED"
    assert sample(False)[0].action == "WAIT"
    second, _ = sample()
    assert second.details["indicator_exit_episode"] == 2
    assert [x.quantity for x in broker.sent] == quantities
    assert trades.get("T").open_quantity == 1000 - sum(quantities)
    assert sample()[0].action == "WAIT"


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("repeat", [True, False])
def test_e_cancelled_before_settlement_does_not_consume_next_condition(tmp_path, monkeypatch, mode, repeat):
    broker, queue, trades, rules, execution, sample = e_book(tmp_path, monkeypatch, mode=mode, repeat=repeat)
    available = [0]
    monkeypatch.setattr(broker, "get_positions", lambda **_: [{"symbol": "FAKE",
        "openQuantity": broker.quantity, "tradeQuantity": available[0]}])
    _, first = sample()
    assert queue.get(first.intent.id).status == "WAITING_SETTLEMENT"
    assert sample(False)[0].action == "WAIT"
    assert queue.get(first.intent.id).status == "CANCELLED"
    assert rules.claim_signal("FAKE", "SELL", first.intent.candle_key, stream=mode)
    available[0] = 1000
    assert sample()[1].intent is not None
    assert [x.quantity for x in broker.sent] == [300]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("repeat", [True, False])
def test_e_recheck_rejects_old_episode_when_recovery_and_new_exit_precede_execution(
        tmp_path, monkeypatch, mode, repeat):
    broker, queue, trades, _, execution, sample = e_book(tmp_path, monkeypatch, mode=mode, repeat=repeat)
    _, first = sample(send=False)
    assert first.intent.details["indicator_exit_episode"] == 1
    sample(False, send=False)
    decision, _ = sample(send=False)
    assert decision.details["indicator_exit_episode"] == 2

    execution.process_due(phase="OPEN", execution_mode=mode)
    assert queue.get(first.intent.id).status == "CANCELLED"
    assert not broker.sent
    _, next_order = sample()
    assert next_order.intent.details["indicator_exit_episode"] == 2
    assert [order.quantity for order in broker.sent] == [300]
    assert trades.get("T").open_quantity == 700
    assert sample()[0].action == "WAIT" and len(broker.sent) == 1


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_e_recheck_checks_episode_again_after_quote_io(tmp_path, monkeypatch, mode):
    broker, queue, _, _, execution, sample = e_book(tmp_path, monkeypatch, mode=mode)
    _, first = sample(send=False)
    original_quote = execution.quote_provider
    changed = []

    def quote(symbol):
        if not changed:
            changed.append(True)
            sample(False, send=False)
            sample(send=False)
        return original_quote(symbol)

    execution.quote_provider = quote
    execution.process_due(phase="OPEN", execution_mode=mode)
    assert changed and not broker.sent
    assert queue.get(first.intent.id).status == "CANCELLED"
    assert sample()[1].intent.details["indicator_exit_episode"] == 2
    assert [order.quantity for order in broker.sent] == [300]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_versioned_e_waits_for_missing_episode_evidence(tmp_path, monkeypatch, mode):
    from copy import deepcopy
    broker, queue, _, _, execution, sample = e_book(tmp_path, monkeypatch, mode=mode)
    decision, first = sample(send=False)
    missing = deepcopy(decision.to_dict())
    missing["details"].pop("indicator_exit_episode")
    original_provider = execution.sell_decision_provider
    execution.sell_decision_provider = lambda *_args: missing
    execution.process_due(phase="OPEN", execution_mode=mode)
    assert not broker.sent and queue.get(first.intent.id).status == "PENDING"
    execution.sell_decision_provider = original_provider
    sample()
    assert [order.quantity for order in broker.sent] == [300]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_e_keep_retains_its_original_episode_request(tmp_path, monkeypatch, mode):
    broker, queue, _, _, execution, sample = e_book(tmp_path, monkeypatch, mode=mode)
    _, first = sample(send=False)
    queue._update(first.intent.id, sell_wait_policy="KEEP")
    sample(False, send=False)
    sample(send=False)
    execution.process_due(phase="OPEN", execution_mode=mode)
    assert queue.get(first.intent.id).status == "FILLED"
    assert [order.quantity for order in broker.sent] == [300]


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("repeat", [True, False])
@pytest.mark.parametrize("basis,next_quantity", [("ORIGINAL", 300), ("REMAINING", 200)])
def test_e_new_episode_cancels_old_settlement_remainder_and_preserves_fills(
        tmp_path, monkeypatch, mode, repeat, basis, next_quantity):
    broker, queue, trades, rules, execution, sample = e_book(
        tmp_path, monkeypatch, mode=mode, repeat=repeat, basis=basis)
    available = [100]
    monkeypatch.setattr(broker, "get_positions", lambda **_kwargs: [{"symbol": "FAKE",
        "openQuantity": broker.quantity, "tradeQuantity": available[0]}])
    _, first = sample()
    assert queue.get(first.intent.id).filled_quantity == 100
    available[0] = 900
    sample(False, send=False)
    sample(send=False)
    execution.process_due(phase="OPEN", execution_mode=mode)
    old = queue.get(first.intent.id)
    assert old.status == "CANCELLED" and old.filled_quantity == 100
    assert [order.quantity for order in broker.sent] == [100]
    assert rules.position_metrics("FAKE", "T")["indicator_exit_state"]["filled_episode"] == 1
    sample()
    expected = [100, next_quantity] if repeat else [100]
    assert [order.quantity for order in broker.sent] == expected
    assert trades.get("T").open_quantity == 1000 - sum(expected)


@pytest.mark.parametrize("pct", [0, -1, 101, float("nan"), float("inf")])
def test_invalid_e_percent_is_rejected(pct):
    with pytest.raises(ValueError):
        StaticRuleParameters(indicator_exit_sell_pct=pct)


def test_old_settings_keep_full_e_and_percent_roundtrips():
    assert config.AppSettings.from_dict({}).rule_parameters["indicator_exit_sell_pct"] == 100
    assert config.AppSettings.from_dict({}).rule_parameters["indicator_exit_sell_basis"] == "REMAINING"
    assert config.AppSettings.from_dict({}).rule_parameters["indicator_exit_repeat_enabled"] is True
    params = StaticRuleParameters(indicator_exit_sell_pct=50, indicator_exit_sell_basis="ORIGINAL",
                                  indicator_exit_repeat_enabled=False).to_dict()
    assert StaticRuleParameters.from_dict(params).indicator_exit_sell_pct == 50
    assert StaticRuleParameters.from_dict(params).indicator_exit_sell_basis == "ORIGINAL"
    assert StaticRuleParameters.from_dict(params).indicator_exit_repeat_enabled is False
    assert BacktestConfig.from_dict(BacktestConfig(["FPT"], "2026-10-13", "2026-10-13",
        rule_parameters=params).to_dict()).rule_parameters["indicator_exit_sell_pct"] == 50


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_e_broker_partial_fill_finishes_same_order_without_extra_sale(tmp_path, monkeypatch, mode):
    broker, queue, trades, rules, execution, sample = e_book(tmp_path, monkeypatch, mode=mode)
    def partial(intent):
        broker.sent.append(intent)
        raw = {"orderId": "P1", "orderStatus": "PartiallyFilled", "price_unit": "VND",
               "fillQuantity": 100, "averagePrice": 99500, "fee": 0, "tax": 0}
        broker.orders.append(raw)
        broker.quantity -= 100
        return BrokerOrderResult(True, "PartiallyFilled", order_id="P1", raw=raw)
    monkeypatch.setattr(broker, "place_order", partial)
    _, first = sample()
    assert queue.get(first.intent.id).filled_quantity == 100
    assert rules.position_metrics("FAKE", "T")["indicator_exit_state"]["filled_episode"] == 1
    assert sample()[0].action == "WAIT"
    assert len(broker.sent) == 1
    broker.orders[0].update(orderStatus="Filled", fillQuantity=300)
    broker.quantity = 700
    execution.reconcile_working(mode)
    assert queue.get(first.intent.id).status == "FILLED"
    assert trades.get("T").sold_quantity == 300
    assert sample()[0].action == "WAIT" and len(broker.sent) == 1


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("repeat", [True, False])
def test_e_completes_only_original_fraction_when_shares_settle_in_parts(tmp_path, monkeypatch, mode, repeat):
    broker, queue, trades, _, _, sample = e_book(tmp_path, monkeypatch, mode=mode, repeat=repeat)
    available = [100]
    monkeypatch.setattr(broker, "get_positions", lambda **_: [{"symbol": "FAKE",
        "openQuantity": broker.quantity, "tradeQuantity": available[0]}])
    _, first = sample()
    pending = queue.get(first.intent.id)
    assert pending.status == "WAITING_SETTLEMENT" and pending.filled_quantity == 100
    available[0] = 900
    assert sample()[0].action == "WAIT"
    assert [order.quantity for order in broker.sent] == [100, 200]
    assert queue.get(first.intent.id).status == "FILLED"
    assert trades.get("T").open_quantity == 700
    assert sample()[0].action == "WAIT" and len(broker.sent) == 2


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("fault", ["position_price", "bucket"])
def test_e_data_gap_preserves_fills_and_same_partial_settlement_request(tmp_path, monkeypatch, mode, fault):
    broker, queue, trades, rules, execution, sample = e_book(tmp_path, monkeypatch, mode=mode)
    available = [100]
    monkeypatch.setattr(broker, "get_positions", lambda **_: [{"symbol": "FAKE",
        "openQuantity": broker.quantity, "tradeQuantity": available[0]}])
    _, first = sample()
    assert queue.get(first.intent.id).filled_quantity == 100
    available[0] = 900
    rule = StaticRule(sample.params)
    decision = rule.evaluate({"symbol": "FAKE", "signal_mode": "REALTIME",
        "previous_indicators": {"sell_ema_fast": 101, "sell_ema_slow": 100},
        "indicator_snapshot": {"sell_ema_fast": 99, "sell_ema_slow": 100,
                               "signal_ready": fault != "bucket"}},
        {"position": {"quantity": 900, "avg_price": 100, "current_price": 99.5,
                      "sl_enabled": False, "em_modes": ["IND_EXIT"],
                      "analysis_price_available": fault != "position_price",
                      **rules.position_metrics("FAKE", "T")}})
    if "indicator_exit_state" in decision.details:
        rules.save_indicator_exit_state("FAKE", "T", decision.details["indicator_exit_state"])
    provider = execution.sell_decision_provider
    execution.sell_decision_provider = lambda *_: decision
    execution.process_due(phase="OPEN", execution_mode=mode)
    waiting = queue.get(first.intent.id)
    assert waiting.status == "WAITING_SETTLEMENT" and waiting.filled_quantity == 100
    assert rules.position_metrics("FAKE", "T")["indicator_exit_state"] == {
        "active": True, "episode": 1, "filled_episode": 1}
    assert [order.quantity for order in broker.sent] == [100]
    execution.sell_decision_provider = provider
    sample()
    assert len(queue.list_all()) == 1 and queue.get(first.intent.id).status == "FILLED"
    assert [order.quantity for order in broker.sent] == [100, 200]
    assert trades.get("T").sold_quantity == 300


@pytest.mark.parametrize("basis,repeat,expected", [("REMAINING",True,[300,200]),
    ("ORIGINAL",True,[300,300]),("REMAINING",False,[300]),("ORIGINAL",False,[300])])
def test_replay_partial_e_rearms_and_does_not_sell_every_minute(tmp_path, basis, repeat, expected):
    day = "2026-10-13"
    prices = [99, 99, 99, 101, 101, 99, 99, 99]
    points = [(f"09:{15+i:02d}", price, price) for i, price in enumerate(prices)]
    points.append(("14:45", 99, 99))
    engine = replay_book(tmp_path, [day], [points], daily_price=100)
    position = _Position("T", "FPT", 1000, 1000, 100, "2026-10-05", "2026-10-07", 0, 100e6,
                         ["IND_EXIT"], sl_pct=-3.5)
    result = engine.run(BacktestConfig(["FPT"], day, day, simulation_mode="REPLAY", fill_session="CONTINUOUS",
        rule_parameters={"buy_window_enabled": False, "sell_signal_use_rsi": False,
                         "indicator_exit_policy": "AUTO", "indicator_exit_sell_pct": 33,
                         "indicator_exit_sell_basis": basis, "indicator_exit_repeat_enabled": repeat}),
        save=False, carry={"cash": 0, "positions": {"FPT": position}})
    sells = [x for x in result.events if x.side == "SELL"]
    assert [x.quantity for x in sells] == expected
    assert all(x.event == "INDICATOR_EXIT" for x in sells)
    assert result.trades[0].remaining_quantity == 1000 - sum(expected)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("basis,expected", [("ORIGINAL",[300,300]),("REMAINING",[300,200])])
def test_e_basis_applies_to_each_new_episode(tmp_path, monkeypatch, mode, basis, expected):
    broker, _, trades, _, _, sample = e_book(tmp_path, monkeypatch, mode=mode, basis=basis)
    sample()
    assert sample()[0].action == "WAIT"
    sample(False);sample()
    assert [x.quantity for x in broker.sent] == expected
    assert trades.get("T").open_quantity == 1000 - sum(expected)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("basis,expected", [("ORIGINAL",300),("REMAINING",100)])
def test_e_original_keeps_buy_quantity_after_another_exit(tmp_path, monkeypatch, mode, basis, expected):
    broker, _, trades, _, _, sample = e_book(tmp_path, monkeypatch, mode=mode, basis=basis)
    trades.record_sell_fill("T", 400, 101)
    broker.quantity = 600
    sample()
    assert broker.sent[0].quantity == expected


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_e_repeat_off_stays_consumed_after_recovery_and_restart(tmp_path, monkeypatch, mode):
    broker, queue, trades, rules, _, sample = e_book(tmp_path, monkeypatch, mode=mode, repeat=False)
    first, _ = sample()
    sample.params.indicator_exit_repeat_enabled = True
    assert sample()[0].action == "WAIT"  # A toggle is not a fresh E episode.
    sample.params.indicator_exit_repeat_enabled = False
    sample(False)
    decision, planned = sample()
    assert decision.details["indicator_exit_episode"] == 2
    assert decision.action == "WAIT" and planned.intent is None
    restored = RuleStateStore(tmp_path / "rules.json")
    assert restored.position_metrics("FAKE", "T")["indicator_exit_state"]["filled_episode"] == 1
    first.details.update(indicator_exit_episode=2)
    stale = StrategyOrderPlanner(queue, trades, restored).plan(first, execution_mode=mode,
        execution_style="MARKET", tick=broker.quote, portfolio={"trade_id":"T","position_quantity":700},
        candle_key="stale")
    assert stale.intent is None and stale.reason == "E_REPEAT_DISABLED"
    assert len(broker.sent) == 1 and trades.get("T").open_quantity == 700
    # The later episode is still unfilled and can act when REPEAT is enabled.
    sample.params.indicator_exit_repeat_enabled = True
    sample()
    assert len(broker.sent) == 2


def test_e_invalid_basis_is_rejected():
    with pytest.raises(ValueError, match="ORIGINAL"):
        StaticRuleParameters(indicator_exit_sell_basis="INVALID")


def test_e_repeat_off_does_not_block_stop_loss():
    decision=StaticRule(StaticRuleParameters(indicator_exit_repeat_enabled=False)).evaluate(
        {"symbol":"FPT"}, {"position":{"quantity":700,"avg_price":100,"current_price":95,
        "em_modes":["IND_EXIT"],"indicator_exit_state":{"active":True,"episode":2,"filled_episode":1}}})
    assert decision.event == "STOP_LOSS" and decision.quantity_fraction == 1


@pytest.mark.parametrize("basis,repeat,expected", [("ORIGINAL",True,[300,300]),
    ("REMAINING",True,[300,200]),("ORIGINAL",False,[300]),("REMAINING",False,[300])])
def test_daily_partial_e_uses_same_basis_and_repeat_as_replay(tmp_path, basis, repeat, expected):
    from datetime import datetime, timedelta
    from viking_v2.backtest.data import HistoricalDataStore, VN_TZ
    from viking_v2.backtest.engine import BacktestEngine
    days=['2026-10-12','2026-10-13','2026-10-14','2026-10-15','2026-10-16','2026-10-19','2026-10-20']
    first=datetime.fromisoformat(days[0]).replace(tzinfo=VN_TZ)
    dates=[first-timedelta(days=260-i) for i in range(260)]
    dates += [datetime.fromisoformat(day).replace(tzinfo=VN_TZ) for day in days]
    prices=[100.]*260+[99,99,101,99,99,99,99]
    data={'t':[int(at.timestamp()) for at in dates],
          **{key:prices for key in ('o','h','l','c')},'v':[10000]*len(prices)}
    store=HistoricalDataStore(root=tmp_path/'daily',fetcher=lambda _s,res,*_:data if res=='1D' else None)
    position=_Position('T','FPT',1000,1000,100,'2026-10-05','2026-10-07',0,100e6,['IND_EXIT'],sl_pct=-3.5)
    result=BacktestEngine(store).run(BacktestConfig(['FPT'],days[0],days[-1],initial_capital=100e6,
        simulation_mode='DAILY',fixed_market_phase='UPTREND',fixed_exposure_pct=100,
        rule_parameters={'buy_window_enabled':False,'sell_signal_use_rsi':False,
            'indicator_exit_policy':'AUTO','indicator_exit_sell_pct':33,
            'indicator_exit_sell_basis':basis,'indicator_exit_repeat_enabled':repeat}),
        save=False,carry={'cash':0,'positions':{'FPT':position}})
    sells=[event for event in result.events if event.side=='SELL']
    assert [event.quantity for event in sells]==expected
    assert all(event.event=='INDICATOR_EXIT' for event in sells)
    assert result.trades[0].remaining_quantity==1000-sum(expected)


@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
def test_e_percent_stays_in_existing_header_and_saves(ui_root, tmp_path, monkeypatch, scale):
    import customtkinter as ctk
    from viking_v2.rules.window import RuleSettingsPopup
    monkeypatch.setattr(config, "ACCOUNTS_ROOT", tmp_path / "accounts")
    ctk.set_widget_scaling(scale)
    popup = RuleSettingsPopup(ui_root, config.AppSettings(), "E_PERCENT", lambda: None)
    try:
        popup.tabs.set("E/M")
        ui_root.update_idletasks()
        entry = popup.indicator_exit_sell
        assert entry.master is popup.exit_card._viking_header
        assert entry.master.winfo_height() <= 36 * entry._get_widget_scaling()
        assert entry.winfo_rootx() + entry.winfo_width() <= popup.exit_card.winfo_rootx() + popup.exit_card.winfo_width()
        basis = popup.indicator_exit_basis_selector
        repeat = popup.indicator_exit_repeat_switch
        assert basis.master is repeat.master
        assert basis.winfo_rootx() + basis.winfo_width() <= repeat.winfo_rootx()
        assert repeat.winfo_rootx() + repeat.winfo_width() <= popup.exit_card.winfo_rootx() + popup.exit_card.winfo_width()
        assert repeat.master.winfo_height() <= 30 * entry._get_widget_scaling()
        popup.indicator_exit_sell_basis.set("GỐC")
        popup.indicator_exit_repeat.set(False)
        entry.delete(0, "end"); entry.insert(0, "50")
        popup.save()
        params = config.load_settings("E_PERCENT").rule_parameters
        assert params["indicator_exit_sell_pct"] == 50
        assert params["indicator_exit_sell_basis"] == "ORIGINAL"
        assert params["indicator_exit_repeat_enabled"] is False
    finally:
        popup._close()
        ctk.set_widget_scaling(1.0)
