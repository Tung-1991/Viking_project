"""Related regression cases; fixtures and assertions are preserved."""
import pytest
from support.tests.protection.test_protection_repeat_v2 import book
from viking_v2.backtest.engine import _normal_policy_fill
from viking_v2.rules.business import StaticRule, StaticRuleParameters
from viking_v2.rules.protection import sale_quantity
from viking_v2.rules.protection import repeat_ready, repeat_trigger_price
from viking_v2.backtest.engine import _Position
from viking_v2.rules.state import RuleStateStore
from viking_v2.backtest.engine import BacktestConfig
from support.tests.backtest.test_memory_protect_backtest_v2 import replay_book


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("allow_below", [False, True])
def test_arm_uses_profit_points_new_high_and_default_repeat_profit_gate(tmp_path, monkeypatch, mode, allow_below):
    broker, _, trades, rules, _, sample = book(tmp_path, monkeypatch, mode=mode)
    sample.params.normal_arm_pct = 4.5
    sample.params.normal_giveback_pct = 2.8
    sample.params.normal_repeat_below_arm_enabled = allow_below
    sample(105.5, peak=5.5)
    first, _ = sample(102.7, peak=5.5)
    assert first.action == "SELL" and first.details["normal_trigger_price"] == pytest.approx(102.7)
    sample(104, peak=5.5)  # Below ARM cannot establish a fresh trailing peak.
    assert sample(101.2, peak=5.5)[0].action == "WAIT"
    sample(108, peak=8)
    second, _ = sample(105.2, peak=8)
    assert second.action == "SELL" and second.details["normal_next_trigger_price"] == pytest.approx(105.2)
    assert second.details["normal_trail_basis"] == "PROFIT_POINTS"
    # The next falling step needs no rebound, but OFF requires >= ARM at sale.
    third, _ = sample(102.4, peak=8)
    assert (third.action == "SELL") is allow_below
    assert [order.quantity for order in broker.sent] == ([300, 300, 300] if allow_below else [300, 300])
    assert rules.position_metrics("FAKE", "T")["mfe_pct"] == 8
    assert trades.get("T").open_quantity == (100 if allow_below else 400)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_repeat_allows_equal_arm_and_a_peak_below_lifetime_high(tmp_path, monkeypatch, mode):
    broker, _, _, rules, _, sample = book(tmp_path, monkeypatch, mode=mode)
    sample.params.normal_arm_pct = 4.5
    sample.params.normal_giveback_pct = 2.8
    sample.params.normal_repeat_below_arm_enabled = False
    sample(110, peak=10)
    sample(107.2, peak=10)
    assert sample(104.4, peak=10)[0].action == "WAIT"
    sample(108, peak=10)  # A lower post-sale peak still raises the next step.
    decision, _ = sample(105.2, peak=10)
    assert decision.action == "SELL"
    sample(107.3, peak=10)
    decision, _ = sample(104.5, peak=10)
    assert decision.action == "SELL"  # Exactly +4.5%, not strictly above it.
    assert len(broker.sent) == 3
    assert rules.position_metrics("FAKE", "T")["mfe_pct"] == 10


@pytest.mark.parametrize("allow_below,expected", [(False, [110.2, 107.4, 104.6]),
                                                   (True, [110.2, 107.4, 104.6, 101.8])])
def test_fourth_repeat_at_one_point_eight_requires_below_arm_mode(tmp_path, monkeypatch, allow_below, expected):
    broker, _, _, _, _, sample = book(tmp_path, monkeypatch)
    sample.params.normal_arm_pct = 4.5
    sample.params.normal_giveback_pct = 2.8
    sample.params.normal_repeat_below_arm_enabled = allow_below
    sample(113, peak=13)
    for price in [110.2, 107.4, 104.6, 101.8, 99]:
        sample(price, peak=13)
    assert [order.details["current_price"] for order in broker.sent] == pytest.approx(expected)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_repeat_minimum_profit_is_checked_again_before_keep_handoff(tmp_path, monkeypatch, mode):
    broker, queue, _, _, execution, sample = book(tmp_path, monkeypatch, mode=mode)
    sample.params.normal_arm_pct = 4.5
    sample.params.normal_giveback_pct = 2.8
    sample.params.normal_repeat_below_arm_enabled = False
    sample(108, peak=8)
    sample(105.2, peak=8)
    sample(108, peak=8)
    _, planned = sample(105.2, peak=8, send=False)
    assert planned.intent
    queue._update(planned.intent.id, sell_wait_policy="KEEP")
    broker.quote.update(price=104.4, bid=104.4, ask=104.4)
    execution.process_due(phase="OPEN", execution_mode=mode)
    assert len(broker.sent) == 1 and queue.get(planned.intent.id).status == "CANCELLED"


# protect profit only
@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("basis,expected", [("ORIGINAL", [300, 300, 300]), ("REMAINING", [300, 200, 100])])
def test_twelve_percent_peak_repeats_only_while_profit_remains_positive(tmp_path, monkeypatch, mode, basis, expected):
    broker, _, trades, _, _, sample = book(tmp_path, monkeypatch, mode=mode, basis=basis)
    sample.params.normal_arm_pct = 4.5
    sample.params.normal_giveback_pct = 2.8
    assert sample(112, peak=12)[0].action == "WAIT"
    prices = [112 - 2.8 * n for n in (1, 2, 3)]
    for price in prices:
        assert sample(price, peak=12)[0].action == "SELL"
    assert [x.quantity for x in broker.sent] == expected
    assert sample(100, peak=12)[0].action == "WAIT"
    assert len(broker.sent) == 3 and trades.get("T").open_quantity == 1000 - sum(expected)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_four_point_five_arm_sells_first_pullback_but_not_loss_repeat(tmp_path, monkeypatch, mode):
    broker, _, _, _, _, sample = book(tmp_path, monkeypatch, mode=mode)
    sample.params.normal_arm_pct = 4.5
    sample.params.normal_giveback_pct = 2.8
    sample(104.5, peak=4.5)
    first = 104.5 - 2.8
    assert sample(first, peak=4.5)[0].action == "SELL"
    assert first == pytest.approx(101.7)
    assert sample(first - 2.8, peak=4.5)[0].action == "WAIT"
    assert len(broker.sent) == 1


@pytest.mark.parametrize("price", [100, 99, 80])
@pytest.mark.parametrize("policy", ["AUTO", "ALERT"])
def test_intrabar_profit_floor_does_not_sell_a_flat_or_losing_gap(price, policy):
    observation = _normal_policy_fill([{"time": 1, "open": price, "low": price, "high": price}],
        policy=policy, entry_price=100, peak_profit_pct=12, already_armed=True,
        mfe_after_arm_pct=12, arm_pct=4.5, giveback_pct=2.8)
    assert not observation.triggered and observation.fill == 0


@pytest.mark.parametrize("quantity,pct,expected", [(100, 33, 100), (200, 33, 100), (300, 33, 100),
    (600, 33, 100), (1000, 33, 300), (100, 50, 100), (200, 50, 100), (600, 50, 300)])
def test_sale_percent_keeps_existing_lot_rounding(quantity, pct, expected):
    assert sale_quantity(quantity, quantity, pct / 100, "ORIGINAL") == expected
    assert sale_quantity(quantity, quantity, pct / 100, "REMAINING") == expected


def test_stop_loss_still_exits_after_protection_cannot_sell_at_loss():
    rule = StaticRule(StaticRuleParameters(normal_arm_pct=4.5, normal_retention_until_pct=4.5))
    decision = rule.evaluate({"symbol": "FPT", "confirmed_market_state": "UPTREND"},
        {"position": {"quantity": 500, "avg_price": 100, "current_price": 95, "peak_profit_pct": 12,
                      "em_modes": ["NORMAL"], "normal_armed": True}})
    assert decision.event == "STOP_LOSS" and decision.quantity_fraction == 1


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("price", [100, 99.5])
def test_protect_rechecks_positive_profit_immediately_before_handoff(tmp_path, monkeypatch, mode, price):
    broker, queue, trades, _, execution, sample = book(tmp_path, monkeypatch, mode=mode)
    _, planned = sample(105, send=False)
    broker.quote.update(price=price, bid=price, ask=price)
    # Even a cached SELL decision cannot send PROTECT after a gap below cost.
    execution.process_due(phase="OPEN", execution_mode=mode)
    assert queue.get(planned.intent.id).status == "CANCELLED"
    assert not broker.sent and trades.get("T").open_quantity == 1000


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_protect_without_handoff_price_waits_for_evidence(tmp_path, monkeypatch, mode):
    broker, queue, _, _, execution, sample = book(tmp_path, monkeypatch, mode=mode)
    _, planned = sample(105, send=False)
    execution.quote_provider = None
    execution.process_due(phase="OPEN", execution_mode=mode)
    assert queue.get(planned.intent.id).status == "PENDING"
    assert not broker.sent


# protect repeat steps
@pytest.mark.parametrize("stage", ["ARM", "DYN"])
@pytest.mark.parametrize("policy", ["AUTO", "ALERT"])
def test_each_repeat_requires_full_step_even_after_rebound_or_higher_floor(stage, policy):
    prefix = "normal" if stage == "ARM" else "dynamic"
    state = {prefix + ("_alert_count" if policy == "ALERT" else "_protection_count"): 1,
             prefix + ("_last_alert_price" if policy == "ALERT" else "_last_trigger_price"): 105,
             prefix + "_repeat_rearmed": True, prefix + "_last_trigger_level": 107}
    args = dict(stage=stage, policy=policy, repeat=True, level=109, step_pct=2.8, entry_price=100)
    threshold = 102.2 if stage == "ARM" else 105 * .972
    assert repeat_trigger_price(state, **args) == pytest.approx(threshold)
    for price in [108, 105, 104.95, 104.9, threshold + .001]:
        assert not repeat_ready(state, price=price, **args)
    assert repeat_ready(state, price=threshold, **args)
    assert repeat_ready(state, price=threshold - 1, **args)


@pytest.mark.parametrize("step", [0, -1, 100, float("nan"), float("inf")])
def test_invalid_spacing_never_unlocks_an_additional_sale(step):
    state = {"normal_protection_count": 1, "normal_last_trigger_price": 105}
    assert not repeat_ready(state, stage="ARM", policy="AUTO", repeat=True,
                            price=100, level=107, step_pct=step)


def test_first_hit_repeat_off_and_legacy_state():
    args = dict(stage="ARM", policy="AUTO", repeat=False, level=107, step_pct=2.8, entry_price=100)
    assert repeat_ready({}, price=106, **args)
    assert not repeat_ready({}, price=108, **args)
    legacy = {"normal_protection_done": True}
    assert not repeat_ready(legacy, price=100, **args)
    args["repeat"] = True
    assert not repeat_ready(legacy, price=100, **args)
    legacy["normal_last_trigger_price"] = 105
    assert repeat_ready(legacy, price=102, **args)


def test_arm_repeat_does_not_reuse_a_stale_lifetime_floor():
    state = {"normal_protection_count": 1, "normal_last_trigger_price": 105}
    assert repeat_trigger_price(state, stage="ARM", policy="AUTO", repeat=True,
                                level=107.2, step_pct=2.8, entry_price=100) == 102.2


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("dynamic", [False, True])
@pytest.mark.parametrize("basis,expected", [("ORIGINAL", [300, 300]), ("REMAINING", [300, 200])])
def test_both_stages_wait_for_another_full_2_8_percent_decline(mode, dynamic, basis, expected, tmp_path, monkeypatch):
    broker, _, trades, rules, _, sample = book(tmp_path, monkeypatch, mode=mode, basis=basis, dynamic=dynamic)
    sample.params.normal_giveback_pct = 2.8
    price = 103.5 if dynamic else 105
    for index in range(len(expected)):
        decision, planned = sample(price)
        assert decision.action == "SELL" and planned.intent
        anchor = rules.position_metrics("FAKE", "T")["dynamic_last_trigger_price" if dynamic else "normal_last_trigger_price"]
        threshold = anchor * .972 if dynamic else anchor - 2.8
        for hold in [price, price - .05, price - .10, threshold + .001]:
            decision, planned = sample(hold)
            assert decision.action == "WAIT" and planned.intent is None
            assert decision.details["normal_next_trigger_price"] == pytest.approx(threshold)
            assert len(broker.sent) == index + 1
        price = threshold
    assert price < 100 and sample(price)[0].action == "WAIT"
    assert [order.quantity for order in broker.sent] == expected
    assert trades.get("T").sold_quantity == sum(expected)


@pytest.mark.parametrize("opened,low,expected", [(104, 103, 0), (104, 102.2, 102.2),
                                                  (104, 101, 102.2), (101, 100, 101)])
@pytest.mark.parametrize("policy", ["AUTO", "ALERT"])
def test_arm_intrabar_repeat_fills_at_next_step_or_gap_open(opened, low, expected, policy):
    params = StaticRuleParameters(normal_giveback_pct=2.8, normal_policy=policy, normal_repeat_below_arm_enabled=True)
    position = _Position("T", "FAKE", 700, 1000, 100, "2026-10-05", "2026-10-07", 0, 100e6, ["NORMAL"],
                         peak_profit_pct=10, normal_armed=True, normal_count=1, normal_alert_count=1,
                         normal_last_trigger_price=105, normal_last_alert_price=105,
                         normal_trigger_price=107.25)
    result = _normal_policy_fill(
        [{"open": opened, "low": low, "high": 108, "time": 1}],
        policy=policy, entry_price=100, peak_profit_pct=10, already_armed=True,
        mfe_after_arm_pct=10, arm_pct=params.normal_arm_pct, giveback_pct=2.8,
        position=position, params=params,
    )
    assert result.hit_price == pytest.approx(expected)
    assert result.fill == pytest.approx(expected if policy == "AUTO" else 0)
    assert result.triggered == bool(expected)
    assert position.normal_trigger_price == pytest.approx(102.2)


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
def test_price_gap_consumes_only_one_occurrence_and_anchors_at_actual_observation(mode, tmp_path, monkeypatch):
    broker, _, _, _, _, sample = book(tmp_path, monkeypatch, mode=mode)
    sample.params.normal_giveback_pct = 2.8
    sample(105)
    sample(101)  # Gap inside profit creates only one additional sale.
    for price in [101, 100.95, 100.9, 101 * .972 + .001]:
        assert sample(price)[0].action == "WAIT"
    assert len(broker.sent) == 2
    restarted = RuleStateStore(tmp_path / "rules.json").position_metrics("FAKE", "T")
    assert restarted["normal_last_trigger_price"] == 101
    assert not repeat_ready(restarted, stage="ARM", policy="AUTO", repeat=True,
                            price=100.9, level=107, step_pct=2.8)
    sample(101 * .972)  # Below entry: PROTECT stops; SL/E remain independent.
    assert len(broker.sent) == 2


@pytest.mark.parametrize("basis,expected", [("ORIGINAL", [300, 300, 300]), ("REMAINING", [300, 200, 100])])
def test_replay_arm_rebound_raises_floor_and_profit_steps_continue(tmp_path, basis, expected):
    day = "2026-10-13"
    prices = [105, 104.95, 104.9, 108, 105, 102.06, 102, 101.95, 99.20232, 99.20232]
    points = [(f"09:{15 + i:02d}", price, price) for i, price in enumerate(prices)]
    points.append(("14:45", prices[-1], prices[-1]))
    engine = replay_book(tmp_path, [day], [points], daily_price=100)
    position = _Position("T", "FPT", 1000, 1000, 100, "2026-10-05", "2026-10-07", 0, 100e6, ["NORMAL"],
                         peak_profit_pct=10, normal_armed=True, sl_pct=-3.5)
    config = BacktestConfig(["FPT"], day, day, simulation_mode="REPLAY", fill_session="CONTINUOUS",
                           rule_parameters={"buy_window_enabled": False, "normal_sell_basis": basis,
                                            "normal_giveback_pct": 2.8, "normal_repeat_below_arm_enabled": True})
    result = engine.run(config, save=False, carry={"cash": 0, "positions": {"FPT": position}})
    sells = [event for event in result.events if event.side == "SELL"]
    assert [event.quantity for event in sells] == expected
    assert [event.price for event in sells] == pytest.approx([105, 105, 102.06])
    assert all(event.reason == "NORMAL_PROTECTION" for event in sells)


@pytest.mark.parametrize("allow_below", [False, True])
@pytest.mark.parametrize("policy", ["AUTO", "ALERT"])
def test_replay_matches_live_arm_points_new_peak_and_repeat_gate(tmp_path, allow_below, policy):
    day = "2026-10-13"
    prices = [105.5, 102.7, 108, 105.2, 102.4, 99]
    points = [(f"09:{15+i:02d}", price, price) for i, price in enumerate(prices)]
    points.append(("14:45", prices[-1], prices[-1]))
    engine = replay_book(tmp_path, [day], [points], daily_price=100)
    position = _Position("T", "FPT", 1000, 1000, 100, "2026-10-05", "2026-10-07", 0, 100e6,
        ["NORMAL"], peak_profit_pct=5.5, normal_armed=True, sl_pct=-50)
    result = engine.run(BacktestConfig(["FPT"], day, day, simulation_mode="REPLAY", fill_session="CONTINUOUS",
        rule_parameters={"normal_arm_pct": 4.5, "normal_giveback_pct": 2.8, "normal_policy": policy,
                         "normal_retention_until_pct": 4.5,
                         "normal_repeat_below_arm_enabled": allow_below}),
        save=False, carry={"cash": 0, "positions": {"FPT": position}})
    expected = [102.7, 105.2, 102.4] if allow_below else [102.7, 105.2]
    if policy == "AUTO":
        sales = [event for event in result.events if event.side == "SELL"]
        assert [event.price for event in sales] == pytest.approx(expected)
        assert [event.quantity for event in sales] == [300] * len(expected)
    else:
        assert not [event for event in result.events if event.side == "SELL"]
        assert position.normal_alert_count == len(expected)
    assert position.peak_profit_pct == pytest.approx(8)
